# models.py — core dataclasses that represent the topology at every stage of processing.
#
# The three classes form a hierarchy:
#   ApplicationRef   — a single application discovered from the apps repo
#   ClusterTopology  — all apps and components deployed to one cluster
#   TopologySummary  — the full topology: shared baseline + all per-cluster data
from __future__ import annotations

from dataclasses import asdict, dataclass, field


# Represents a single application reference discovered from the apps GitOps repository.
# Stores its normalised name, the cluster it belongs to, optional source path and
# destination namespace parsed from Argo CD manifests, and an origin tag indicating
# how it was discovered ("local", "lib", or "manifest").
@dataclass(slots=True)
class ApplicationRef:
    name: str
    cluster: str
    source_path: str = ""
    destination_namespace: str = ""
    origin: str = "local"
    display_name: str = ""


# Aggregates all topology data for one OpenShift cluster.
# shared_apps — apps this cluster shares with every other OCP cluster (the baseline intersection)
# cluster_specific_apps — apps unique to this cluster
# cluster_scope_components — cluster-scope operators after removing the shared baseline
# baseline_components — snapshot of the shared baseline components (for reference)
# app_families / cluster_scope_component_families — "redhat", "community", or "custom" per app
# rbac_groups — list of [group_name, role_name] pairs from ClusterRoleBinding / RoleBinding YAML
@dataclass(slots=True)
class ClusterTopology:
    cluster: str
    shared_apps: list[str] = field(default_factory=list)
    cluster_specific_apps: list[str] = field(default_factory=list)
    source_paths: dict[str, str] = field(default_factory=dict)
    baseline_components: list[str] = field(default_factory=list)
    cluster_scope_components: list[str] = field(default_factory=list)
    app_families: dict[str, str] = field(default_factory=dict)
    cluster_scope_component_families: dict[str, str] = field(default_factory=dict)
    rbac_groups: list[list[str]] = field(default_factory=list)  # [[group, role], ...]


# Top-level topology summary produced by build_topology_summary() in topology.py.
# This is the central data structure passed to every report builder.
# shared_baseline_apps — apps present in every OCP cluster
# shared_baseline_components — cluster-scope operators present in every OCP cluster
# clusters — per-cluster topology objects (ClusterTopology)
# config_overlay_map — {component: [cluster, ...]} showing which clusters each component overlays
# component_namespaces — {component_name: namespace} inferred from subscriptions and kustomize files
# shared_baseline_component_families — family tags for shared baseline components
@dataclass(slots=True)
class TopologySummary:
    shared_baseline_apps: list[str]
    shared_baseline_components: list[str]
    clusters: list[ClusterTopology]
    config_overlay_map: dict[str, list[str]]
    component_namespaces: dict[str, str] = field(default_factory=dict)
    shared_baseline_component_families: dict[str, str] = field(default_factory=dict)

    # Serialise the full topology to a plain dict suitable for JSON output.
    # Calls dataclasses.asdict() on each ClusterTopology for recursive serialisation.
    def to_dict(self) -> dict:
        return {
            "shared_baseline_apps": self.shared_baseline_apps,
            "shared_baseline_components": self.shared_baseline_components,
            "clusters": [asdict(cluster) for cluster in self.clusters],
            "config_overlay_map": self.config_overlay_map,
            "component_namespaces": self.component_namespaces,
            "shared_baseline_component_families": self.shared_baseline_component_families,
        }
