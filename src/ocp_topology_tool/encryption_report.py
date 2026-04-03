# encryption_report.py — scans the config repo for encryption-related evidence.
#
# Searches every YAML file in the config repo for heuristic indicators of four
# encryption mechanisms and builds a per-component evidence map.
#
# Mechanisms detected:
#   route-tls    — an OpenShift Route with a top-level "tls:" block
#   service-ca   — annotations referencing the OpenShift service-ca signer
#   service-mesh — Istio/Service Mesh CRDs or well-known annotation/namespace references
#   cert-manager — cert-manager.io annotations or Certificate/Issuer/ClusterIssuer kinds
#
# Public entry point:
#   build_encryption_report(summary, config_repo) — returns the full report dict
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


def _has_route_tls(text: str) -> bool:
    if "kind: Route" not in text:
        return False
    # Simple YAML-aware heuristic: any tls key in the route manifest body.
    return re.search(r"(?m)^\s*tls\s*:\s*$", text) is not None


def _has_service_ca_usage(text: str) -> bool:
    indicators = (
        "service-ca.crt",
        "openshift-service-ca.crt",
        "service.beta.openshift.io/serving-cert-secret-name",
        "service.alpha.openshift.io/serving-cert-secret-name",
    )
    return any(ind in text for ind in indicators)


def _has_service_mesh_usage(text: str) -> bool:
    if re.search(
        r"kind:\s*(PeerAuthentication|DestinationRule|VirtualService|Gateway|ServiceMeshControlPlane|ServiceMeshMemberRoll)",
        text,
    ):
        return True
    indicators = ("istio-system", "mtls:", "local-gateway.knative-serving", "sidecar.istio.io")
    return any(ind in text for ind in indicators)


def _has_cert_manager_usage(text: str) -> bool:
    if "cert-manager.io" in text:
        return True
    return re.search(r"kind:\s*(Certificate|Issuer|ClusterIssuer)", text) is not None


# Return the set of index keys that should be associated with the given YAML file.
# Keys are derived from: top-level config-repo folder name, file stem, parent folder name,
# and metadata.name field. These keys are used to link evidence back to component names.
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

    # If this is a Route, its name usually maps to an app/service node.
    if "kind: Route" in text and metadata_name:
        keys.add(metadata_name)

    return {k for k in keys if k}


def _scan_encryption_index(config_repo: Path) -> dict[str, dict[str, list[str]]]:
    """Return key-indexed encryption evidence map.

    Walks all non-skipped YAML files in the config repo, detects which encryption
    mechanisms each file contains, and builds a nested dict:
    {key: {mechanism: [relative_file_paths, ...]}}.
    Multiple keys may point to the same file (e.g. both the component folder and metadata.name).
    """
    evidence_by_key: dict[str, dict[str, list[str]]] = {}

    for yaml_file in config_repo.rglob("*.yaml"):
        if any(part in _SKIP_DIRS for part in yaml_file.parts):
            continue
        try:
            text = yaml_file.read_text()
        except OSError:
            continue

        mechanisms: list[str] = []
        if _has_route_tls(text):
            mechanisms.append("route-tls")
        if _has_service_ca_usage(text):
            mechanisms.append("service-ca")
        if _has_service_mesh_usage(text):
            mechanisms.append("service-mesh")
        if _has_cert_manager_usage(text):
            mechanisms.append("cert-manager")

        if not mechanisms:
            continue

        rel_path = str(yaml_file.relative_to(config_repo))
        for key in _file_keys(config_repo, yaml_file, text):
            entry = evidence_by_key.setdefault(key, {})
            for mechanism in mechanisms:
                entry.setdefault(mechanism, []).append(rel_path)

    # Deduplicate and sort files for stable output.
    for mechanism_map in evidence_by_key.values():
        for mechanism, files in list(mechanism_map.items()):
            mechanism_map[mechanism] = sorted(set(files))

    return evidence_by_key


# Build and return the encryption evidence report for all components in the topology summary.
# For each component name, performs an exact key match then a normalised fallback match
# against the evidence index to handle minor naming variations.
# Returns a summary dict with coverage statistics and a per-component entries list.
def build_encryption_report(summary: TopologySummary, config_repo: Path) -> dict[str, object]:
    index = _scan_encryption_index(config_repo)

    names = set(summary.shared_baseline_apps) | set(summary.shared_baseline_components)
    for cluster in summary.clusters:
        names.update(cluster.cluster_specific_apps)
        names.update(cluster.cluster_scope_components)

    # Build normalized reverse index for fuzzy key matching.
    normalized_key_map: dict[str, set[str]] = {}
    for key in index:
        normalized_key_map.setdefault(_normalize(key), set()).add(key)

    entries: list[dict[str, object]] = []
    mechanism_counts: dict[str, int] = {}
    matched_count = 0

    for name in sorted(names):
        evidence: dict[str, list[str]] = {}

        # Exact key match first.
        if name in index:
            for mechanism, files in index[name].items():
                evidence.setdefault(mechanism, []).extend(files)

        # Normalized match fallback.
        norm = _normalize(name)
        for key in normalized_key_map.get(norm, set()):
            for mechanism, files in index[key].items():
                evidence.setdefault(mechanism, []).extend(files)

        # Deduplicate evidence paths.
        for mechanism, files in list(evidence.items()):
            evidence[mechanism] = sorted(set(files))

        mechanisms = sorted(evidence.keys())
        if mechanisms:
            matched_count += 1
            for mechanism in mechanisms:
                mechanism_counts[mechanism] = mechanism_counts.get(mechanism, 0) + 1

        entries.append(
            {
                "name": name,
                "mechanisms": mechanisms,
                "has_encryption_evidence": bool(mechanisms),
                "evidence": evidence,
            }
        )

    return {
        "total_names": len(names),
        "names_with_encryption_evidence": matched_count,
        "coverage_pct": round((matched_count / len(names) * 100), 1) if names else 0.0,
        "mechanism_counts": mechanism_counts,
        "entries": entries,
    }
