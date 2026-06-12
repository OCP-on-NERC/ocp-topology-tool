# network_report.py — scans the config repo for OPERATOR network exposure and isolation evidence.
#
# NOTE: This report is about OPERATOR/SERVICE network exposure, not infrastructure networking.
# For infrastructure VLAN/subnet info, see data/network-hosts-summary.json.
#
# Searches every YAML file in the config repo for two Kubernetes resource kinds:
#   Route          — indicates external network exposure
#   NetworkPolicy  — indicates intentional network isolation/segmentation
#
# For each topology component, the report classifies it as:
#   exposure:  "external-route" or "internal-only"
#   isolation: "network-policy-evidence" or "no-network-policy-evidence"
#
# Public entry point:
#   build_network_report(summary, config_repo) — returns the full report dict
from __future__ import annotations

from pathlib import Path
import re

from ocp_topology_tool.models import TopologySummary


_SKIP_DIRS = {".git", "scripts", "ci", "__pycache__"}


# Normalise a string to lowercase alphanumeric for fuzzy component name matching.
def _normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _extract_yaml_field(text: str, field: str) -> str:
    match = re.search(rf"(?m)^\s*{re.escape(field)}:\s*(.+?)\s*$", text)
    return match.group(1).strip().strip("\"'") if match else ""


def _is_route_tls_or_route(text: str) -> bool:
    return "kind: Route" in text


def _is_network_policy(text: str) -> bool:
    return "kind: NetworkPolicy" in text


# Return the set of index keys that should be associated with the given YAML file.
# Mirrors the same key derivation used in encryption_report._file_keys.
def _file_keys(config_repo: Path, yaml_file: Path, text: str) -> set[str]:
    keys: set[str] = set()
    try:
        rel = yaml_file.relative_to(config_repo)
    except ValueError:
        return keys

    if rel.parts:
        top = rel.parts[0]
        if top != "cluster-scope":
            keys.add(top)

    keys.add(yaml_file.stem)
    keys.add(yaml_file.parent.name)

    metadata_name = _extract_yaml_field(text, "name")
    if metadata_name:
        keys.add(metadata_name)

    return {k for k in keys if k}


def _scan_network_evidence(config_repo: Path) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Return two key-indexed maps:

    Walks all non-skipped YAML files in the config repo and builds:
    1) route evidence files by key    — files containing an OpenShift Route
    2) networkpolicy evidence files by key — files containing a NetworkPolicy
    """
    route_by_key: dict[str, list[str]] = {}
    network_policy_by_key: dict[str, list[str]] = {}

    for yaml_file in config_repo.rglob("*.yaml"):
        if any(part in _SKIP_DIRS for part in yaml_file.parts):
            continue
        try:
            text = yaml_file.read_text()
        except OSError:
            continue

        has_route = _is_route_tls_or_route(text)
        has_network_policy = _is_network_policy(text)
        if not has_route and not has_network_policy:
            continue

        rel_path = str(yaml_file.relative_to(config_repo))
        for key in _file_keys(config_repo, yaml_file, text):
            if has_route:
                route_by_key.setdefault(key, []).append(rel_path)
            if has_network_policy:
                network_policy_by_key.setdefault(key, []).append(rel_path)

    for evidence_map in (route_by_key, network_policy_by_key):
        for key, files in list(evidence_map.items()):
            evidence_map[key] = sorted(set(files))

    return route_by_key, network_policy_by_key


# Collect all component and application names from the topology summary into a sorted list.
# This is the canonical list of names against which network evidence is matched.
def _collect_names(summary: TopologySummary) -> list[str]:
    names = set(summary.shared_baseline_apps) | set(summary.shared_baseline_components)
    for cluster in summary.clusters:
        names.update(cluster.cluster_specific_apps)
        names.update(cluster.cluster_scope_components)
    return sorted(names)


# Return the deduplicated, sorted list of evidence file paths for a given component name.
# Tries an exact key match first, then falls back to a normalised string comparison
# so minor naming variations (e.g. hyphens vs underscores) are resolved.
def _match_evidence(name: str, evidence_by_key: dict[str, list[str]]) -> list[str]:
    files: set[str] = set()
    if name in evidence_by_key:
        files.update(evidence_by_key[name])

    target = _normalize(name)
    for key, key_files in evidence_by_key.items():
        if _normalize(key) == target:
            files.update(key_files)

    return sorted(files)


# Build and return the network exposure and isolation report for all components
# in the topology summary. Each component is classified by exposure (route present
# or not) and isolation (NetworkPolicy present or not), using both exact and
# normalised key matching. Returns a summary dict with counts and a per-component
# entries list.
def build_network_report(summary: TopologySummary, config_repo: Path) -> dict[str, object]:
    route_map, np_map = _scan_network_evidence(config_repo)
    names = _collect_names(summary)

    entries: list[dict[str, object]] = []
    exposure_counts = {"external-route": 0, "internal-only": 0}
    isolation_counts = {
        "network-policy-evidence": 0,
        "no-network-policy-evidence": 0,
    }

    for name in names:
        route_files = _match_evidence(name, route_map)
        np_files = _match_evidence(name, np_map)

        exposure_class = "external-route" if route_files else "internal-only"
        isolation_class = "network-policy-evidence" if np_files else "no-network-policy-evidence"

        exposure_counts[exposure_class] += 1
        isolation_counts[isolation_class] += 1

        entries.append(
            {
                "name": name,
                "exposure": {
                    "class": exposure_class,
                    "route_evidence_files": route_files,
                },
                "isolation": {
                    "class": isolation_class,
                    "network_policy_evidence_files": np_files,
                },
            }
        )

    return {
        "total_names": len(names),
        "focus_dimensions": [
            "exposure-via-route",
            "networkpolicy-isolation-evidence",
        ],
        "exposure_counts": exposure_counts,
        "isolation_counts": isolation_counts,
        "entries": entries,
    }
