# cli.py — command-line interface and top-level orchestration for ocp-topology-tool.
#
# Exported entry point: main() called by both the installed ocp-topology script
# and python -m ocp_topology_tool.
#
# Execution order in main():
#   1. Parse arguments via build_parser()
#   2. Build TopologySummary from all input repos
#   3. Filter clusters (small-cluster prompt, then explicit--exclude-cluster list)
#   4. Write topology-summary.json
#   5. Build version index from optional CSV input
#   6. Optionally write version report, encryption report, network report
#   7. Optionally generate draw.io XML
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from ocp_topology_tool.drawio import build_drawio_xml, build_version_mapping_report, load_version_index
from ocp_topology_tool.encryption_report import build_encryption_report
from ocp_topology_tool.network_report import build_network_report
from ocp_topology_tool.config_repo import subscription_version_indexes
from ocp_topology_tool.topology import build_topology_summary
from ocp_topology_tool.models import TopologySummary


# Count how many swimlanes a cluster will render in the draw.io diagram.
# The count is: 1 (apps lane) + the number of distinct namespaces in the
# cluster's cluster-scope components (each namespace gets its own swimlane).
# Falls back to cluster_specific_apps when cluster_scope_components is empty.
def _cluster_swimlane_count(summary: TopologySummary, cluster_name: str) -> int:
    cluster = next((c for c in summary.clusters if c.cluster == cluster_name), None)
    if cluster is None:
        return 0
    components = cluster.cluster_scope_components or cluster.cluster_specific_apps
    namespaces = {
        summary.component_namespaces.get(component, "unknown")
        for component in components
    }
    # One apps swimlane + namespace swimlanes in the cluster-scope section.
    return 1 + len(namespaces)


# Filter clusters whose swimlane count is below min_cluster_operators.
# On a TTY, prompts the user interactively for each small cluster.
# In non-interactive (piped/script) mode, automatically skips all small clusters.
# If keep_small_clusters is True or the threshold is 0, returns the summary unchanged.
def _filter_small_clusters(summary: TopologySummary, min_cluster_operators: int, keep_small_clusters: bool) -> TopologySummary:
    if keep_small_clusters or min_cluster_operators <= 0:
        return summary

    small_clusters = [
        c.cluster
        for c in summary.clusters
        if _cluster_swimlane_count(summary, c.cluster) < min_cluster_operators
    ]
    if not small_clusters:
        return summary

    skip: set[str] = set()
    if sys.stdin.isatty():
        for cluster_name in small_clusters:
            count = _cluster_swimlane_count(summary, cluster_name)
            answer = input(
                f"Cluster '{cluster_name}' has {count} swimlanes (<{min_cluster_operators}). Skip it? [Y/n]: "
            ).strip().lower()
            if answer in {"", "y", "yes"}:
                skip.add(cluster_name)
    else:
        for cluster_name in small_clusters:
            count = _cluster_swimlane_count(summary, cluster_name)
            print(
                f"Skipping cluster '{cluster_name}' ({count} swimlanes < {min_cluster_operators}). "
                "Use --keep-small-clusters to keep it."
            )
        skip = set(small_clusters)

    if not skip:
        return summary

    filtered_clusters = [c for c in summary.clusters if c.cluster not in skip]
    return TopologySummary(
        shared_baseline_apps=summary.shared_baseline_apps,
        shared_baseline_components=summary.shared_baseline_components,
        clusters=filtered_clusters,
        config_overlay_map=summary.config_overlay_map,
        component_namespaces=summary.component_namespaces,
        shared_baseline_component_families=summary.shared_baseline_component_families,
    )


# Remove all clusters named in the excluded list from the summary.
# Applied after _filter_small_clusters so explicit exclusions always win.
def _filter_excluded_clusters(summary: TopologySummary, excluded: list[str]) -> TopologySummary:
    excluded_set = {name.strip() for name in excluded if name and name.strip()}
    if not excluded_set:
        return summary

    filtered_clusters = [c for c in summary.clusters if c.cluster not in excluded_set]
    return TopologySummary(
        shared_baseline_apps=summary.shared_baseline_apps,
        shared_baseline_components=summary.shared_baseline_components,
        clusters=filtered_clusters,
        config_overlay_map=summary.config_overlay_map,
        component_namespaces=summary.component_namespaces,
        shared_baseline_component_families=summary.shared_baseline_component_families,
    )


# Return path unchanged if it does not exist; otherwise find the next available
# incremented path (stem-1.ext, stem-2.ext, ...) and print a notice to stdout.
# Used to avoid silently overwriting output files that may be open in draw.io.
def _prefer_new_path_if_exists(path: Path) -> Path:
    if not path.exists():
        return path

    candidate = path.with_name(f"{path.stem}-1{path.suffix}")
    idx = 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{idx}{path.suffix}")
        idx += 1
    print(f"Output {path} exists, writing to {candidate} instead.")
    return candidate


# Build and return the ArgumentParser with all supported flags.
# See USER_DOCS.md for a full description of each option.
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build OCP topology summary from config + apps repos.")
    parser.add_argument("--config-repo", required=True, type=Path, help="Path to nerc-ocp-config")
    parser.add_argument("--apps-repo", required=True, type=Path, help="Path to nerc-ocp-apps")
    parser.add_argument(
        "--k8s-operators-repo",
        type=Path,
        default=None,
        help="Optional path to nerc-k8s-operators",
    )
    parser.add_argument(
        "--mss-keycloak-repo",
        type=Path,
        default=None,
        help="Optional path to mss-keycloak",
    )
    parser.add_argument(
        "--min-cluster-operators",
        type=int,
        default=5,
        help="Prompt/skip clusters with fewer swimlanes than this threshold (0 to disable)",
    )
    parser.add_argument(
        "--keep-small-clusters",
        action="store_true",
        help="Keep clusters below --min-cluster-operators without prompting/skipping",
    )
    parser.add_argument(
        "--exclude-cluster",
        action="append",
        default=[],
        help="Cluster name to always exclude (repeatable)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("out/topology-summary.json"),
        help="Output JSON path",
    )
    parser.add_argument(
        "--drawio-out",
        type=Path,
        default=None,
        help="Optional Draw.io XML output path",
    )
    parser.add_argument(
        "--csv-versions",
        type=Path,
        default=None,
        help="Path to 'oc get csv' output for injecting operator versions",
    )
    parser.add_argument(
        "--unmatched-versions-out",
        type=Path,
        default=None,
        help="Optional path to write sorted unmatched names (one per line)",
    )
    parser.add_argument(
        "--version-report-out",
        type=Path,
        default=None,
        help="Optional path to write full version mapping report JSON (with source tags)",
    )
    parser.add_argument(
        "--encryption-report-out",
        type=Path,
        default=None,
        help="Optional path to write encryption evidence report JSON",
    )
    parser.add_argument(
        "--operator-network-report-out",
        type=Path,
        default=None,
        help="Optional path to write operator network report JSON (exposure + isolation)",
    )
    parser.add_argument(
        "--network-report-out",
        type=Path,
        dest="operator_network_report_out",
        default=None,
        help="[DEPRECATED: use --operator-network-report-out] Optional path to write operator network report JSON",
    )
    parser.add_argument(
        "--network-hosts-summary",
        type=Path,
        default=Path("data/network-hosts-summary.json"),
        help="Optional path to network hosts summary JSON (VLAN/subnet/node inventory; default: data/network-hosts-summary.json)",
    )
    parser.add_argument(
        "--external-services-in",
        type=Path,
        default=None,
        help="Optional JSON file defining external service swimlanes and data flows",
    )
    parser.add_argument(
        "--user-access-profiles-in",
        type=Path,
        default=None,
        help="Optional JSON file defining per-cluster user roles/types and access",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    summary = build_topology_summary(
        args.config_repo.resolve(),
        args.apps_repo.resolve(),
        k8s_operators_repo=args.k8s_operators_repo.resolve() if args.k8s_operators_repo else None,
        mss_keycloak_repo=args.mss_keycloak_repo.resolve() if args.mss_keycloak_repo else None,
    )
    summary = _filter_small_clusters(
        summary,
        min_cluster_operators=args.min_cluster_operators,
        keep_small_clusters=args.keep_small_clusters,
    )
    summary = _filter_excluded_clusters(summary, args.exclude_cluster)

    out_path = _prefer_new_path_if_exists(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary.to_dict(), indent=2))
    print(f"Wrote topology summary to {out_path}")

    ver_index = load_version_index(args.csv_versions) if args.csv_versions else {}
    sub_start_idx, sub_channel_idx = subscription_version_indexes(args.config_repo.resolve())

    report = build_version_mapping_report(
        summary,
        ver_index,
        subscription_startingcsv_index=sub_start_idx,
        subscription_channel_index=sub_channel_idx,
    )

    enc_report = None
    if args.encryption_report_out is not None or args.drawio_out is not None:
        enc_report = build_encryption_report(summary, args.config_repo.resolve())

    if args.unmatched_versions_out is not None:
        args.unmatched_versions_out.parent.mkdir(parents=True, exist_ok=True)
        unmatched = report["unmapped_names"]
        text = "\n".join(unmatched)
        if text:
            text += "\n"
        args.unmatched_versions_out.write_text(text)
        print(
            f"Wrote unmatched version names to {args.unmatched_versions_out} "
            f"({report['unmapped_count']} of {report['total_names']})"
        )

    if args.version_report_out is not None:
        args.version_report_out.parent.mkdir(parents=True, exist_ok=True)
        args.version_report_out.write_text(json.dumps(report, indent=2))
        print(f"Wrote version mapping report to {args.version_report_out}")

    if args.encryption_report_out is not None:
        args.encryption_report_out.parent.mkdir(parents=True, exist_ok=True)
        assert enc_report is not None
        args.encryption_report_out.write_text(json.dumps(enc_report, indent=2))
        print(
            f"Wrote encryption report to {args.encryption_report_out} "
            f"({enc_report['names_with_encryption_evidence']} of {enc_report['total_names']})"
        )

    if args.operator_network_report_out is not None:
        args.operator_network_report_out.parent.mkdir(parents=True, exist_ok=True)
        network_report = build_network_report(summary, args.config_repo.resolve())
        args.operator_network_report_out.write_text(json.dumps(network_report, indent=2))
        print(
            f"Wrote operator network report to {args.operator_network_report_out} "
            f"({network_report['total_names']} names)"
        )

    if args.drawio_out is not None:
        drawio_out_path = _prefer_new_path_if_exists(args.drawio_out)
        drawio_out_path.parent.mkdir(parents=True, exist_ok=True)
        assert enc_report is not None
        enc_map = {
            entry["name"]: entry["mechanisms"]
            for entry in enc_report["entries"]
            if entry["mechanisms"]
        }
        external_services = None
        if args.external_services_in is not None:
            external_services = json.loads(args.external_services_in.read_text())
        user_access_profiles = None
        if args.user_access_profiles_in is not None:
            user_access_profiles = json.loads(args.user_access_profiles_in.read_text())
        network_hosts_summary = None
        if args.network_hosts_summary is not None and args.network_hosts_summary.exists():
            network_hosts_summary = json.loads(args.network_hosts_summary.read_text())
        drawio_out_path.write_text(
            build_drawio_xml(
                summary,
                version_index=ver_index,
                subscription_startingcsv_index=sub_start_idx,
                subscription_channel_index=sub_channel_idx,
                encryption_mechanisms=enc_map,
                external_services=external_services,
                user_access_profiles=user_access_profiles,
                network_hosts_summary=network_hosts_summary,
            )
        )
        print(f"Wrote draw.io diagram to {drawio_out_path}")
    return 0

