# apps_repo.py — discovers and normalises application data from the apps GitOps repository.
#
# The apps repo is expected to follow the nerc-ocp-apps convention:
#   clusters/<cluster-name>/kustomization.yaml  — resource list per cluster
#   clusters/<cluster-name>/**/*.yaml           — Argo CD Application manifests
#   clusters/lib/                               — shared overlays referenced across clusters
#
# Public API used by topology.py:
#   cluster_resource_refs()        — lightweight discovery from kustomization resource lists
#   application_manifest_refs()    — detailed discovery from Argo CD Application manifests
#   parse_kustomization_resources() — low-level kustomization.yaml resource list parser
from __future__ import annotations

import re
from pathlib import Path

from ocp_topology_tool.models import ApplicationRef


RESOURCE_LINE = re.compile(r"^\s*-\s+(.+?)\s*$")


# Normalise an application name by stripping cluster-specific suffixes and prefixes.
# If a source_path is provided and its first path segment is a well-known non-application
# directory (e.g. "policy", "webhooks", "vault"), the segment is used as the name directly.
# Otherwise, cluster-environment suffixes like -infra, -prod, -edu, -test are stripped so
# the same logical application is identified consistently across all clusters.
def normalize_app_name(name: str, source_path: str = "") -> str:
    raw = name.strip().rstrip("/")
    path = source_path.strip().rstrip("/")

    if path and not path.startswith("{{"):
        first = path.split("/", 1)[0]
        if first not in {"policy", "webhooks", "vault"}:
            return first
        if first == "vault":
            parts = path.split("/")
            if len(parts) >= 2:
                return f"vault-{parts[1]}"

    normalized = raw.lower().strip()
    for suffix in (
        "-infra",
        "-prod",
        "-obs",
        "-edu",
        "-test",
        "-beta-test",
    ):
        if normalized.endswith(suffix):
            normalized = normalized[: -len(suffix)]
    for prefix in (
        "nerc-ocp-infra-",
        "nerc-ocp-prod-",
        "nerc-ocp-obs-",
        "nerc-ocp-edu-",
        "nerc-ocp-test-",
        "nerc-ocp-beta-test-",
    ):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix):]
    return normalized


# Return the list of per-cluster directories in the apps repo.
# Looks inside clusters/ and excludes the shared "lib" directory.
def cluster_dirs(apps_repo: Path) -> list[Path]:
    clusters_root = apps_repo / "clusters"
    if not clusters_root.exists():
        return []
    return sorted(
        path
        for path in clusters_root.iterdir()
        if path.is_dir() and path.name != "lib"
    )


# Parse the "resources:" list from a kustomization.yaml file.
# Returns raw resource strings in declaration order.
# Returns an empty list if the file does not exist or has no resources section.
def parse_kustomization_resources(kustomization_file: Path) -> list[str]:
    if not kustomization_file.exists():
        return []

    resources: list[str] = []
    in_resources = False
    for raw_line in kustomization_file.read_text().splitlines():
        line = raw_line.rstrip()
        if line.startswith("resources:"):
            in_resources = True
            continue
        if in_resources and line and not line.startswith(" ") and not line.startswith("-"):
            break
        if in_resources:
            match = RESOURCE_LINE.match(line)
            if match:
                resources.append(match.group(1).strip())
    return resources


# Build a lightweight mapping of {cluster_name: [ApplicationRef, ...]} by reading only
# each cluster's top-level kustomization.yaml resource list. Faster than scanning for
# Argo CD manifests but less detailed (no source path or destination namespace).
# References that come from ../lib/ are tagged origin="lib"; others are origin="local".
def cluster_resource_refs(apps_repo: Path) -> dict[str, list[ApplicationRef]]:
    refs_by_cluster: dict[str, list[ApplicationRef]] = {}
    for cluster_dir in cluster_dirs(apps_repo):
        resources = parse_kustomization_resources(cluster_dir / "kustomization.yaml")
        refs: list[ApplicationRef] = []
        for resource in resources:
            cleaned = resource.rstrip("/")
            origin = "lib" if cleaned.startswith("../lib/") else "local"
            display_name = Path(cleaned).name
            name = normalize_app_name(display_name)
            refs.append(
                ApplicationRef(
                    name=name,
                    display_name=display_name,
                    cluster=cluster_dir.name,
                    origin=origin,
                )
            )
        refs_by_cluster[cluster_dir.name] = refs
    return refs_by_cluster


# Extract the source.path declared by kustomization patch blocks in each cluster's
# kustomization.yaml. Returns {cluster_name: {app_name: source_path}}.
# Used by application_manifest_refs() to resolve patched source paths that override
# the path declared in the Application manifest itself.
def kustomization_patch_source_paths(apps_repo: Path) -> dict[str, dict[str, str]]:
    paths_by_cluster: dict[str, dict[str, str]] = {}
    for cluster_dir in cluster_dirs(apps_repo):
        kustomization_file = cluster_dir / "kustomization.yaml"
        if not kustomization_file.exists():
            continue

        cluster_paths: dict[str, str] = {}
        current_target_name = ""
        in_patch_block = False
        for raw_line in kustomization_file.read_text().splitlines():
            line = raw_line.rstrip("\n")
            stripped = line.strip()

            target_name_match = re.match(r"^\s*name:\s+(.+?)\s*$", line)
            if target_name_match and current_target_name == "":
                current_target_name = target_name_match.group(1).strip().strip("\"'")
                continue

            if re.match(r"^\s*patch:\s*\|\s*$", line):
                in_patch_block = True
                continue

            if in_patch_block and "/spec/source/path" in stripped:
                continue

            if in_patch_block and re.match(r"^\s*value:\s+(.+?)\s*$", line):
                if current_target_name:
                    value = re.match(r"^\s*value:\s+(.+?)\s*$", line).group(1).strip().strip("\"'")
                    cluster_paths[normalize_app_name(current_target_name, value)] = value
                current_target_name = ""
                in_patch_block = False
                continue

            if stripped.startswith("- target:"):
                current_target_name = ""
                in_patch_block = False

        paths_by_cluster[cluster_dir.name] = cluster_paths
    return paths_by_cluster


# Lightweight YAML field extractor using regex; avoids a full YAML parse.
def _extract_field(text: str, field: str) -> str:
    match = re.search(rf"(?m)^\s*{re.escape(field)}:\s*(.+)\s*$", text)
    return match.group(1).strip().strip("\"'") if match else ""


# Scan all YAML files in the apps repo for Argo CD Application manifests (kind: Application).
# Extracts name, destination cluster/namespace, and source path from each manifest.
# Applies kustomization patch overrides so the recorded source path reflects the final
# deployed path rather than the manifest's default value.
# Returns one ApplicationRef per discovered Application manifest.
def application_manifest_refs(apps_repo: Path) -> list[ApplicationRef]:
    patch_source_paths = kustomization_patch_source_paths(apps_repo)
    refs: list[ApplicationRef] = []
    for cluster_dir in cluster_dirs(apps_repo):
        for yaml_file in cluster_dir.rglob("*.yaml"):
            try:
                text = yaml_file.read_text()
            except OSError:
                continue
            if "kind: Application" not in text:
                continue

            name = _extract_field(text, "name") or yaml_file.parent.name
            destination_name = ""
            source_path = ""
            destination_namespace = ""

            in_destination = False
            in_source = False
            for line in text.splitlines():
                if re.match(r"^\s*destination:\s*$", line):
                    in_destination = True
                    in_source = False
                    continue
                if re.match(r"^\s*source:\s*$", line):
                    in_source = True
                    in_destination = False
                    continue
                if re.match(r"^\S", line):
                    in_destination = False
                    in_source = False
                if in_destination:
                    destination_name = destination_name or _extract_field(line, "name")
                    destination_namespace = destination_namespace or _extract_field(line, "namespace")
                if in_source:
                    source_path = source_path or _extract_field(line, "path")

            resolved_path = patch_source_paths.get(cluster_dir.name, {}).get(
                normalize_app_name(name, source_path),
                source_path,
            )
            normalized_name = normalize_app_name(name, resolved_path)

            refs.append(
                ApplicationRef(
                    name=normalized_name,
                    cluster=cluster_dir.name,
                    source_path=resolved_path,
                    destination_namespace=destination_namespace,
                    origin="manifest",
                    display_name=name,
                )
            )
    return refs
