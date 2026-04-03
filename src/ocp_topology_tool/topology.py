# topology.py — synthesises a TopologySummary from one or more GitOps repositories.
#
# Orchestration flow inside build_topology_summary():
#   1. Apps repo   — discover per-cluster application sets and Argo CD source paths
#   2. Config repo — build operator family, namespace, version, and RBAC indexes
#   3. k8s-operators repo (optional) — add shift-cluster operator apps with inferred namespaces
#   4. mss-keycloak repo (optional) — add Keycloak + OAuth client apps to nerc-shift-1
#   5. Compute shared baselines by set intersection across OCP clusters
#   6. Return TopologySummary populated with all per-cluster ClusterTopology objects
#
# Namespace inference for k8s-operators resources is done via kustomize file inspection
# (see _infer_k8s_resource_namespace) rather than relying on live cluster state.
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from ocp_topology_tool.apps_repo import (
    application_manifest_refs,
    cluster_resource_refs,
    parse_kustomization_resources,
)
from ocp_topology_tool.config_repo import (
    cluster_rbac_groups,
    cluster_scope_overlay_items,
    operator_family_indexes,
    operator_namespace_index,
    overlay_clusters_by_component,
)
from ocp_topology_tool.models import ClusterTopology, TopologySummary


# Strip .yaml extension and trailing slashes from a kustomization resource path
# to produce a short canonical name suitable for use as an app/component identifier.
def _sanitize_resource_name(resource: str) -> str:
    cleaned = resource.strip().rstrip("/")
    base = Path(cleaned).name
    if base.endswith(".yaml"):
        base = base[:-5]
    return base.strip()


# Extract the value of a top-level "namespace:" field from a raw YAML string.
# Returns an empty string if no namespace field is found.
def _extract_namespace_from_text(text: str) -> str:
    match = re.search(r"(?m)^\s*namespace\s*:\s*(.+?)\s*$", text)
    return match.group(1).strip().strip("\"'") if match else ""


# Read the namespace field from a kustomization.yaml file.
# Returns an empty string if the file does not exist or is unreadable.
def _read_kustomization_namespace(kustomization_file: Path) -> str:
    if not kustomization_file.exists():
        return ""
    try:
        return _extract_namespace_from_text(kustomization_file.read_text())
    except OSError:
        return ""


# Infer the Kubernetes namespace for a resource in the k8s-operators repo by
# inspecting kustomize files in priority order:
#   1. Overlay-level kustomization.yaml namespace field
#   2. Base-level kustomization.yaml namespace field
#   3. Base bases/ kustomization.yaml namespace field
#   4. Literal namespace field in the overlay YAML file itself
#   5. Falls back to "cluster-config" for overlay YAML files without a namespace field,
#      or to the sanitised resource name as a last resort.
def _infer_k8s_resource_namespace(k8s_operators_repo: Path, cluster: str, resource: str) -> str:
    cleaned = resource.strip().rstrip("/")
    default_ns = _sanitize_resource_name(cleaned) or "unknown"

    overlay_resource_dir = k8s_operators_repo / "k8s" / "overlays" / cluster / cleaned
    if overlay_resource_dir.is_dir():
        ns = _read_kustomization_namespace(overlay_resource_dir / "kustomization.yaml")
        if ns:
            return ns

    base_name = _sanitize_resource_name(cleaned)
    base_dir = k8s_operators_repo / "k8s" / "base" / base_name
    if base_dir.exists():
        ns = _read_kustomization_namespace(base_dir / "kustomization.yaml")
        if ns:
            return ns
        ns = _read_kustomization_namespace(base_dir / "bases" / "kustomization.yaml")
        if ns:
            return ns

    overlay_yaml = k8s_operators_repo / "k8s" / "overlays" / cluster / cleaned
    if overlay_yaml.is_file():
        try:
            ns = _extract_namespace_from_text(overlay_yaml.read_text())
        except OSError:
            ns = ""
        if ns:
            return ns
        return "cluster-config"

    return default_ns


# Walk all overlay directories in the k8s-operators repo and build:
#   - a {cluster_name: set(app_names)} mapping
#   - a {app_name: namespace} mapping (inferred via _infer_k8s_resource_namespace)
# Returns both as a tuple. Clusters not present in the repo are absent from the dict.
def _k8s_overlay_apps_by_cluster(k8s_operators_repo: Path) -> tuple[dict[str, set[str]], dict[str, str]]:
    overlays_root = k8s_operators_repo / "k8s" / "overlays"
    if not overlays_root.exists():
        return {}, {}

    results: dict[str, set[str]] = {}
    namespaces: dict[str, str] = {}
    for overlay_dir in sorted(p for p in overlays_root.iterdir() if p.is_dir()):
        resources = parse_kustomization_resources(overlay_dir / "kustomization.yaml")
        apps: set[str] = set()
        for resource in resources:
            app_name = _sanitize_resource_name(resource)
            if not app_name:
                continue
            apps.add(app_name)
            namespaces.setdefault(
                app_name,
                _infer_k8s_resource_namespace(k8s_operators_repo, overlay_dir.name, resource),
            )
        results[overlay_dir.name] = apps
    return results, namespaces


# Parse the mss-keycloak repository overlay for the given cluster and return:
#   - a set of application names (Keycloak core resources + OAuth clients)
#   - a {app_name: source_path} dict for traceability
# The "../../base" reference in the overlay kustomization is expanded to include
# the base resource list; clients/*.yaml files are included individually.
# All returned apps are tagged with namespace "keycloak" by the caller.
def _mss_keycloak_apps(mss_keycloak_repo: Path, cluster: str = "nerc-shift-1") -> tuple[set[str], dict[str, str]]:
    overlay_kustomization = mss_keycloak_repo / "k8s" / "overlays" / cluster / "kustomization.yaml"
    if not overlay_kustomization.exists():
        return set(), {}

    resources = parse_kustomization_resources(overlay_kustomization)
    apps: set[str] = set()
    source_paths: dict[str, str] = {}

    for resource in resources:
        cleaned = resource.strip().rstrip("/")
        if cleaned == "../../base":
            base_resources = parse_kustomization_resources(mss_keycloak_repo / "k8s" / "base" / "kustomization.yaml")
            for base_resource in base_resources:
                app_name = _sanitize_resource_name(base_resource)
                if not app_name or app_name == "namespace":
                    continue
                apps.add(app_name)
                source_paths[app_name] = f"mss-keycloak/k8s/base/{base_resource}"
            continue

        if cleaned.startswith("clients/") and cleaned.endswith(".yaml"):
            app_name = _sanitize_resource_name(cleaned)
            apps.add(app_name)
            source_paths[app_name] = f"mss-keycloak/k8s/overlays/{cluster}/{cleaned}"

    return apps, source_paths


# Build and return the full TopologySummary from all input repositories.
# Required: config_repo (operator/RBAC metadata) and apps_repo (application deployments).
# Optional: k8s_operators_repo and mss_keycloak_repo for extra cluster/app coverage.
#
# Shared baseline is computed as the intersection of app sets across OCP clusters only
# (clusters discovered in the apps repo); shift clusters from the k8s-operators repo
# are not included in the baseline intersection.
def build_topology_summary(
    config_repo: Path,
    apps_repo: Path,
    k8s_operators_repo: Path | None = None,
    mss_keycloak_repo: Path | None = None,
) -> TopologySummary:
    cluster_resources = cluster_resource_refs(apps_repo)
    manifest_refs = application_manifest_refs(apps_repo)
    config_overlay_map = overlay_clusters_by_component(config_repo)
    component_family, _subscription_family, bundle_family = operator_family_indexes(config_repo)
    component_namespaces = operator_namespace_index(config_repo)
    rbac_map = cluster_rbac_groups(config_repo)

    ocp_clusters = sorted(cluster_resources.keys())

    cluster_app_sets: dict[str, set[str]] = {
        cluster: {ref.name for ref in refs}
        for cluster, refs in cluster_resources.items()
    }

    manifest_path_by_cluster: dict[str, dict[str, str]] = defaultdict(dict)
    for ref in manifest_refs:
        if ref.source_path:
            manifest_path_by_cluster[ref.cluster][ref.name] = ref.source_path

    if k8s_operators_repo is not None:
        k8s_overlay_apps, k8s_namespaces = _k8s_overlay_apps_by_cluster(k8s_operators_repo)
        for app_name, ns in k8s_namespaces.items():
            component_namespaces.setdefault(app_name, ns)

        for cluster, apps in k8s_overlay_apps.items():
            if apps:
                cluster_app_sets.setdefault(cluster, set()).update(apps)
                for app in apps:
                    manifest_path_by_cluster[cluster].setdefault(app, f"k8s/overlays/{cluster}/{app}")

    if mss_keycloak_repo is not None:
        apps, app_paths = _mss_keycloak_apps(mss_keycloak_repo, cluster="nerc-shift-1")
        if apps:
            cluster_app_sets.setdefault("nerc-shift-1", set()).update(apps)
            for app, source_path in app_paths.items():
                manifest_path_by_cluster["nerc-shift-1"][app] = source_path
                component_namespaces.setdefault(app, "keycloak")

    baseline = set()
    ocp_app_sets = [cluster_app_sets[c] for c in ocp_clusters if c in cluster_app_sets]
    if ocp_app_sets:
        baseline = set.intersection(*ocp_app_sets)

    def family_for_app(app_name: str, source_path: str) -> str:
        if source_path and not source_path.startswith("{{"):
            first = source_path.split("/", 1)[0]
            if first == "vault":
                first = "vault"
            if first in component_family:
                return component_family[first]
        if app_name in component_family:
            return component_family[app_name]
        if app_name in bundle_family:
            return bundle_family[app_name]
        return "custom"

    cluster_scope_items: dict[str, list[str]] = {}
    for cluster in sorted(cluster_app_sets):
        cluster_scope_path = manifest_path_by_cluster.get(cluster, {}).get("cluster-scope", "")
        if cluster_scope_path.startswith("cluster-scope/overlays/"):
            overlay_cluster = cluster_scope_path.split("cluster-scope/overlays/", 1)[1].split("/", 1)[0]
            cluster_scope_items[cluster] = cluster_scope_overlay_items(config_repo, overlay_cluster)
        else:
            cluster_scope_items[cluster] = []

    shared_baseline_components = []
    item_sets = [set(items) for items in cluster_scope_items.values() if items]
    if item_sets:
        shared_baseline_components = sorted(set.intersection(*item_sets))
    shared_baseline_component_families = {
        comp: bundle_family.get(comp, "custom")
        for comp in shared_baseline_components
    }

    clusters: list[ClusterTopology] = []
    for cluster in sorted(cluster_app_sets):
        all_apps = cluster_app_sets[cluster]
        cluster_items = set(cluster_scope_items.get(cluster, []))
        app_families = {
            app: family_for_app(app, manifest_path_by_cluster.get(cluster, {}).get(app, ""))
            for app in sorted(all_apps - baseline)
        }
        cluster_scope_component_families = {
            comp: bundle_family.get(comp, "custom")
            for comp in sorted(cluster_items - set(shared_baseline_components))
        }
        cluster_rbac = rbac_map.get(cluster, [])
        clusters.append(
            ClusterTopology(
                cluster=cluster,
                shared_apps=sorted(all_apps & baseline),
                cluster_specific_apps=sorted(all_apps - baseline),
                source_paths=manifest_path_by_cluster.get(cluster, {}),
                baseline_components=shared_baseline_components,
                cluster_scope_components=sorted(cluster_items - set(shared_baseline_components)),
                app_families=app_families,
                cluster_scope_component_families=cluster_scope_component_families,
                rbac_groups=[[g, r] for g, r in cluster_rbac],
            )
        )

    return TopologySummary(
        shared_baseline_apps=sorted(baseline),
        shared_baseline_components=shared_baseline_components,
        clusters=clusters,
        config_overlay_map=config_overlay_map,
        component_namespaces=component_namespaces,
        shared_baseline_component_families=shared_baseline_component_families,
    )
