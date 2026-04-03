# config_repo.py — parses the config GitOps repository for cluster topology metadata.
#
# The config repo is expected to follow the nerc-ocp-config convention:
#   <component>/overlays/<cluster-name>/kustomization.yaml  — per-cluster component overlays
#   cluster-scope/overlays/<cluster-name>/kustomization.yaml — per-cluster operator bundle lists
#   cluster-scope/base/operators.coreos.com/subscriptions/  — Subscription YAML files
#   cluster-scope/bundles/                                  — named operator bundle kustomizations
#
# Public API used by topology.py and cli.py:
#   overlay_clusters_by_component()  — which clusters each component is deployed to
#   cluster_scope_overlay_items()    — operator items for one cluster's cluster-scope overlay
#   operator_family_indexes()        — family (redhat/community/custom) per component/subscription
#   operator_namespace_index()       — install namespace per operator/bundle
#   subscription_version_indexes()   — startingCSV version and channel per subscription
#   cluster_rbac_groups()            — RBAC group bindings per cluster
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re


# Parse a named YAML list section (e.g. "resources" or "components") from a
# kustomization.yaml file. Returns raw item strings in declaration order.
def _parse_kustomization_section(kustomization_file: Path, section: str) -> list[str]:
    if not kustomization_file.exists():
        return []

    items: list[str] = []
    in_section = False
    for raw_line in kustomization_file.read_text().splitlines():
        line = raw_line.rstrip()
        if line.startswith(f"{section}:"):
            in_section = True
            continue
        if in_section and line and not line.startswith(" ") and not line.startswith("-"):
            break
        if in_section and line.lstrip().startswith("-"):
            items.append(line.split("-", 1)[1].strip())
    return items


# Derive a short canonical component name from a kustomization item path.
# Handles bundle paths (/bundles/<name>), component paths (/components/<name>),
# and relative paths (../../base/... is skipped; ../<name> returns the last segment).
# Returns None for items that should not be indexed (e.g. common overlays, clusterversion).
def _overlay_item_name(item: str) -> str | None:
    cleaned = item.rstrip("/")
    if cleaned == "../common":
        return None
    if "/bundles/" in cleaned:
        return cleaned.split("/bundles/", 1)[1].split("/", 1)[0]
    if "/components/" in cleaned:
        return cleaned.split("/components/", 1)[1]
    if cleaned.startswith("../../base/"):
        return None
    if cleaned == "clusterversion.yaml":
        return None
    if cleaned.startswith("../"):
        return cleaned.split("/")[-1]
    return cleaned


# Build a mapping of {component_name: [cluster_name, ...]} by scanning all
# <component>/overlays/ directories in the config repo. Used to determine
# which clusters each config-repo component is deployed to.
def overlay_clusters_by_component(config_repo: Path) -> dict[str, list[str]]:
    mapping: dict[str, set[str]] = defaultdict(set)
    for top_dir in sorted(config_repo.iterdir()):
        if not top_dir.is_dir() or top_dir.name.startswith("."):
            continue
        overlays_dir = top_dir / "overlays"
        if not overlays_dir.exists():
            continue
        for overlay in overlays_dir.iterdir():
            if overlay.is_dir():
                mapping[top_dir.name].add(overlay.name)
    return {component: sorted(clusters) for component, clusters in mapping.items()}


# Return the sorted list of operator/bundle names referenced in the
# cluster-scope overlay for the given cluster. Combines both the
# "resources" and "components" sections of the overlay kustomization.
def cluster_scope_overlay_items(config_repo: Path, cluster: str) -> list[str]:
    kustomization_file = config_repo / "cluster-scope" / "overlays" / cluster / "kustomization.yaml"
    resources = _parse_kustomization_section(kustomization_file, "resources")
    components = _parse_kustomization_section(kustomization_file, "components")
    items = {
        name
        for raw in resources + components
        if (name := _overlay_item_name(raw)) is not None
    }
    return sorted(items)


# Map an OLM subscription source string to a family tag.
# "redhat-operators" -> "redhat", "community-operators" -> "community", else "custom".
def _family_from_source(source: str) -> str:
    value = (source or "").strip().lower()
    if value == "redhat-operators":
        return "redhat"
    if value == "community-operators":
        return "community"
    return "custom"


# Lightweight top-level YAML field extractor using regex; avoids a full YAML parse.
def _extract_yaml_field(text: str, field: str) -> str:
    match = re.search(rf"(?m)^\s*{re.escape(field)}:\s*(.+?)\s*$", text)
    return match.group(1).strip().strip("\"'") if match else ""


def _extract_spec_field(text: str, field: str) -> str:
    """Extract a field nested under spec: from a YAML string using lightweight regex."""
    spec_match = re.search(r"(?ms)^spec\s*:\s*(.*?)(?:^\S|\Z)", text)
    if not spec_match:
        return ""
    spec_block = spec_match.group(1)
    field_match = re.search(rf"(?m)^\s*{re.escape(field)}\s*:\s*(.+?)\s*$", spec_block)
    if not field_match:
        return ""
    return field_match.group(1).strip().strip("\"'")


def _parse_csv_version(value: str) -> str:
    """Extract version suffix from CSV name like package.v1.2.3 or package.1.2.3."""
    if not value:
        return ""
    m = re.search(r"\.(v\d)", value)
    if m:
        return value[m.start() + 1 :].strip()
    m2 = re.search(r"\.(\d)", value)
    if m2:
        return value[m2.start() + 1 :].strip()
    return ""


def operator_family_indexes(config_repo: Path) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Return indexes for family lookups.

    Returns a tuple of:
    1) component -> family
    2) subscription_name -> family
    3) cluster_scope_bundle_name -> family
    """
    component_family: dict[str, str] = {}
    subscription_family: dict[str, str] = {}
    bundle_family: dict[str, str] = {}

    skip = {".git", "scripts", "ci", "__pycache__"}

    for yaml_file in config_repo.rglob("*.yaml"):
        if any(part in skip for part in yaml_file.parts):
            continue
        try:
            text = yaml_file.read_text()
        except OSError:
            continue
        if "kind: Subscription" not in text:
            continue

        source = _extract_yaml_field(text, "source")
        name = _extract_yaml_field(text, "name")
        family = _family_from_source(source)

        if name:
            subscription_family[name] = family
        # Also index by folder name so callers that use folder names find it
        subscription_family.setdefault(yaml_file.parent.name, family)

        try:
            rel = yaml_file.relative_to(config_repo)
        except ValueError:
            continue
        if rel.parts:
            top_component = rel.parts[0]
            if top_component != "cluster-scope":
                component_family.setdefault(top_component, family)

    bundles_root = config_repo / "cluster-scope" / "bundles"
    if bundles_root.exists():
        for bundle_dir in sorted(path for path in bundles_root.iterdir() if path.is_dir()):
            kustomization = bundle_dir / "kustomization.yaml"
            if not kustomization.exists():
                continue
            resources = _parse_kustomization_section(kustomization, "resources")
            families: set[str] = set()
            for item in resources:
                if "/subscriptions/" in item:
                    sub = item.split("/subscriptions/", 1)[1].split("/", 1)[0]
                    # Subscription folder names and metadata.name are often aligned.
                    families.add(subscription_family.get(sub, "custom"))
            if "redhat" in families:
                bundle_family[bundle_dir.name] = "redhat"
            elif "community" in families:
                bundle_family[bundle_dir.name] = "community"
            elif families:
                bundle_family[bundle_dir.name] = "custom"

    return component_family, subscription_family, bundle_family


def operator_namespace_index(config_repo: Path) -> dict[str, str]:
    """Return a mapping of {name: namespace} for all Subscription resources and bundles.

    Bundle names are mapped to the namespace of their first referenced subscription.
    """
    sub_namespace: dict[str, str] = {}
    skip = {".git", "scripts", "ci", "__pycache__"}

    for yaml_file in config_repo.rglob("*.yaml"):
        if any(part in skip for part in yaml_file.parts):
            continue
        try:
            text = yaml_file.read_text()
        except OSError:
            continue
        if "kind: Subscription" not in text:
            continue
        name = _extract_yaml_field(text, "name")
        namespace = _extract_yaml_field(text, "namespace")
        if name and namespace:
            sub_namespace[name] = namespace
        # Also index by folder name so bundle lookups using folder names resolve
        folder_name = yaml_file.parent.name
        if namespace and folder_name:
            sub_namespace.setdefault(folder_name, namespace)

    # Build namespace from OperatorGroups — folder name matches subscription folder name.
    # OperatorGroup metadata.namespace is the install namespace for operators without
    # an inline namespace in their Subscription.
    og_namespace: dict[str, str] = {}
    og_root = config_repo / "cluster-scope" / "base" / "operators.coreos.com" / "operatorgroups"
    if og_root.exists():
        for og_dir in og_root.iterdir():
            if not og_dir.is_dir():
                continue
            for og_file in og_dir.glob("*.yaml"):
                try:
                    text = og_file.read_text()
                except OSError:
                    continue
                if "kind: OperatorGroup" not in text:
                    continue
                ns = _extract_yaml_field(text, "namespace")
                if ns:
                    og_namespace[og_dir.name] = ns

    # Merge OperatorGroup namespaces into sub_namespace for any folder that had no inline namespace
    for folder, ns in og_namespace.items():
        sub_namespace.setdefault(folder, ns)

    bundle_namespace: dict[str, str] = {}
    bundles_root = config_repo / "cluster-scope" / "bundles"
    if bundles_root.exists():
        for bundle_dir in sorted(p for p in bundles_root.iterdir() if p.is_dir()):
            kustomization = bundle_dir / "kustomization.yaml"
            if not kustomization.exists():
                continue
            resources = _parse_kustomization_section(kustomization, "resources")
            for item in resources:
                if "/subscriptions/" in item:
                    sub = item.split("/subscriptions/", 1)[1].split("/", 1)[0]
                    ns = sub_namespace.get(sub)
                    if ns and bundle_dir.name not in bundle_namespace:
                        bundle_namespace[bundle_dir.name] = ns
                        break
                if "/namespaces/" in item:
                    # Fallback: derive namespace from the namespace resource path itself
                    ns_name = item.split("/namespaces/", 1)[1].split("/", 1)[0]
                    if ns_name and bundle_dir.name not in bundle_namespace:
                        bundle_namespace[bundle_dir.name] = ns_name

    return {**sub_namespace, **bundle_namespace}


def subscription_version_indexes(config_repo: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Return subscription-derived indexes:

    1) package/name -> parsed version from spec.startingCSV
    2) package/name -> spec.channel
    """
    starting_csv_index: dict[str, str] = {}
    channel_index: dict[str, str] = {}
    skip = {".git", "scripts", "ci", "__pycache__"}

    for yaml_file in config_repo.rglob("*.yaml"):
        if any(part in skip for part in yaml_file.parts):
            continue
        try:
            text = yaml_file.read_text()
        except OSError:
            continue
        if "kind: Subscription" not in text:
            continue

        package_name = _extract_spec_field(text, "name")
        metadata_name = _extract_yaml_field(text, "name")
        folder_name = yaml_file.parent.name

        keys = [k for k in {package_name, metadata_name, folder_name} if k]
        starting_csv = _extract_spec_field(text, "startingCSV")
        channel = _extract_spec_field(text, "channel")

        if starting_csv:
            version = _parse_csv_version(starting_csv)
            if version:
                for key in keys:
                    starting_csv_index[key] = version

        if channel:
            for key in keys:
                channel_index.setdefault(key, channel)

    return starting_csv_index, channel_index


def _parse_binding_groups(text: str) -> list[tuple[str, str]]:
    """Extract (group_name, role_ref_name) pairs from a ClusterRoleBinding or RoleBinding YAML.

    Returns only non-system Group subjects.
    """
    results: list[tuple[str, str]] = []
    role_ref = _extract_yaml_field(text, "name")  # first `name:` is metadata.name — skip
    # Find roleRef.name specifically
    role_match = re.search(r"(?m)^roleRef\s*:.*?^\s+name:\s*(.+?)\s*$", text, re.DOTALL)
    role_name = role_match.group(1).strip().strip("\"'") if role_match else ""
    # Walk subjects block
    in_subjects = False
    current_kind = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("subjects:"):
            in_subjects = True
            continue
        if in_subjects and stripped.startswith("- "):
            current_kind = ""
        if not in_subjects:
            continue
        if re.match(r"^[a-zA-Z]", line) and not line.startswith(" ") and not stripped.startswith("-"):
            in_subjects = False
            continue
        if "kind:" in stripped:
            current_kind = stripped.split("kind:", 1)[1].strip().strip("\"'")
        if "name:" in stripped and current_kind == "Group":
            name = stripped.split("name:", 1)[1].strip().strip("\"'")
            if name and not name.startswith("system:"):
                results.append((name, role_name))
    return results


def cluster_rbac_groups(config_repo: Path) -> dict[str, list[tuple[str, str]]]:
    """Return {cluster_name: [(group, role), ...]} by following the kustomize include chain.

    Only includes CRBs that a cluster's kustomization (or its ../common parent) actually references.
    Does NOT blindly include every CRB file in base/.
    """
    crb_base = config_repo / "cluster-scope" / "base" / "rbac.authorization.k8s.io" / "clusterrolebindings"
    bundles_root = config_repo / "cluster-scope" / "bundles"
    overlays_root = config_repo / "cluster-scope" / "overlays"

    # Build lookup: CRB folder name → [(group, role)]
    crb_groups: dict[str, list[tuple[str, str]]] = {}
    if crb_base.exists():
        for crb_dir in crb_base.iterdir():
            if not crb_dir.is_dir():
                continue
            for yaml_file in crb_dir.glob("*.yaml"):
                try:
                    text = yaml_file.read_text()
                except OSError:
                    continue
                if "kind: ClusterRoleBinding" not in text:
                    continue
                pairs = _parse_binding_groups(text)
                if pairs:
                    crb_groups[crb_dir.name] = pairs

    # Build lookup: bundle name → [crb folder names it references]
    bundle_crbs: dict[str, list[str]] = {}
    if bundles_root.exists():
        for bundle_dir in bundles_root.iterdir():
            if not bundle_dir.is_dir():
                continue
            kust = bundle_dir / "kustomization.yaml"
            if not kust.exists():
                continue
            resources = _parse_kustomization_section(kust, "resources")
            refs = []
            for item in resources:
                if "/clusterrolebindings/" in item:
                    crb_name = item.split("/clusterrolebindings/", 1)[1].split("/", 1)[0]
                    refs.append(crb_name)
            if refs:
                bundle_crbs[bundle_dir.name] = refs

    def _crb_pairs_for_kustomization(kust_file: Path) -> list[tuple[str, str]]:
        """Collect (group, role) pairs from CRBs and bundles referenced in a kustomization file."""
        results: list[tuple[str, str]] = []
        if not kust_file.exists():
            return results
        resources = (
            _parse_kustomization_section(kust_file, "resources")
            + _parse_kustomization_section(kust_file, "components")
        )
        for item in resources:
            if "/clusterrolebindings/" in item:
                crb_name = item.split("/clusterrolebindings/", 1)[1].split("/", 1)[0]
                results.extend(crb_groups.get(crb_name, []))
            elif "/bundles/" in item:
                bundle_name = item.split("/bundles/", 1)[1].split("/", 1)[0]
                for crb_name in bundle_crbs.get(bundle_name, []):
                    results.extend(crb_groups.get(crb_name, []))
        return results

    # Resolve what the common overlay contributes to every cluster that includes it
    common_kust = overlays_root / "common" / "kustomization.yaml"
    common_pairs = _crb_pairs_for_kustomization(common_kust)

    bindmap: dict[str, list[tuple[str, str]]] = {}

    if not overlays_root.exists():
        return bindmap

    for cluster_dir in sorted(p for p in overlays_root.iterdir() if p.is_dir()):
        if cluster_dir.name == "common":
            continue
        kust = cluster_dir / "kustomization.yaml"
        if not kust.exists():
            continue

        seen: set[tuple[str, str]] = set()
        pairs: list[tuple[str, str]] = []

        def _add(new_pairs: list[tuple[str, str]]) -> None:
            for p in new_pairs:
                if p not in seen:
                    seen.add(p)
                    pairs.append(p)

        # Include common overlay's CRBs when the cluster references ../common
        resources = _parse_kustomization_section(kust, "resources")
        if any("../common" in r for r in resources):
            _add(common_pairs)

        # Cluster-specific CRBs and bundles
        _add(_crb_pairs_for_kustomization(kust))

        # Per-cluster clusterrolebindings/ overlay directory
        crb_overlay_dir = cluster_dir / "clusterrolebindings"
        if crb_overlay_dir.exists():
            for yaml_file in sorted(crb_overlay_dir.rglob("*.yaml")):
                if "kustomization" in yaml_file.name:
                    continue
                try:
                    text = yaml_file.read_text()
                except OSError:
                    continue
                _add(_parse_binding_groups(text))

        if pairs:
            bindmap[cluster_dir.name] = pairs

    return bindmap
