# drawio.py — generates draw.io XML architecture diagrams from a TopologySummary.
#
# Layout overview:
#   LEFT column  — infrastructure/observability/test clusters (nerc-ocp-infra, obs, test)
#   RIGHT column — user-facing clusters (shift-0, shift-1, hypershift2, prod, edu)
#   TOP-LEFT     — Shared Baseline swimlane (apps and cluster-scope operators common to all clusters)
#   ABOVE boundary — external services (AWS, GitHub) and user annotation stacks
#   MGHPCC Data Centre — dashed boundary box drawn around all cluster swimlanes
#
# Key module-level constants:
#   CLUSTER_COLORS       — (fill, stroke) per cluster; extend to add new cluster colour themes
#   VERSION_ALIASES      — canonical-name overrides for CSV fuzzy matching; add new operators here
#   DATA_CENTER_STROKE   — single colour constant shared by the boundary box, label, and legend
#
# Public entry points:
#   load_version_index()         — parse an 'oc get csv' file into a version lookup dict
#   build_version_mapping_report() — produce the version mapping JSON for all topology names
#   build_drawio_xml()           — generate the complete draw.io XML string
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

from ocp_topology_tool.models import ClusterTopology, TopologySummary


LEFT_COLUMN = {"nerc-ocp-infra", "nerc-ocp-obs", "nerc-ocp-test"}
LEFT_CLUSTER_ORDER = ["nerc-ocp-infra", "nerc-ocp-obs", "nerc-ocp-test"]
RIGHT_CLUSTER_ORDER = [
    "nerc-shift-0",
    "nerc-shift-1",
    "hypershift2",
    "local",
    "openstack",
    "weka",
    "nerc-ocp-prod",
    "nerc-ocp-edu",
]
CLUSTER_COLORS = {
    "Shared Baseline": ("#e3f2fd", "#1565c0"),
    "nerc-ocp-infra": ("#e8f4f8", "#0077aa"),
    "nerc-ocp-obs": ("#fff3e0", "#e65100"),
    "nerc-ocp-prod": ("#e8f5e9", "#2e7d32"),
    "nerc-ocp-test": ("#f3e5f5", "#7b1fa2"),
    "nerc-ocp-edu": ("#fce4ec", "#c2185b"),
    "nerc-shift-0": ("#eceff1", "#607d8b"),
    "nerc-shift-1": ("#e0e0e0", "#616161"),
    "openstack": ("#e1f5fe", "#0277bd"),
    "weka": ("#fff8e1", "#ef6c00"),
}

ITEM_HEIGHT = 34
ITEM_GAP = 4
ITEM_H_GAP = 4   # horizontal gap between items in a row
NS_HEADER_HEIGHT = 24
NS_PADDING = 10
NS_GAP = 8
FULL_CLUSTER_WIDTH = 900
COMPACT_CLUSTER_WIDTH = 450
FULL_APP_LANE_WIDTH = 868
COMPACT_APP_LANE_WIDTH = 414
FULL_NS_LANE_WIDTH = 430
COMPACT_NS_LANE_WIDTH = 204
COMPACT_NESTED_SWIMLANE_THRESHOLD = 16
DATA_CENTER_PAD_LEFT = 60
DATA_CENTER_PAD_RIGHT = 20
DATA_CENTER_PAD_TOP = 40
DATA_CENTER_PAD_BOTTOM = 24
DATA_CENTER_STROKE = "#009900"
NS_INNER_WIDTH = FULL_NS_LANE_WIDTH  # usable width inside a namespace swimlane
ITEM_MAX_WIDTH = NS_INNER_WIDTH - 8  # items never wider than the lane
NS_STYLE = "swimlane;fontStyle=1;fontSize=12;fillColor=#f7fbff;strokeColor=#5b9bd5;startSize=24;"

FAMILY_COLORS = {
    "redhat": ("#dae8fc", "#6c8ebf"),
    "community": ("#d5e8d4", "#82b366"),
    "custom": ("#fff2cc", "#d6b656"),
}

VERSION_ALIASES = {
    "ansible-automation-platform-operator": "aap-operator",
    "amq-broker-rhel8-operator": "amq-broker-operator",
    "amq-streams-operator": "amqstreams",
    "logging": "cluster-logging",
    "openshift-custom-metrics-autoscaler-controller": "custom-metrics-autoscaler",
    "openshift-custom-metrics-autoscaler-operator": "custom-metrics-autoscaler",
    "elasticsearch-eck-operator": "elasticsearch-eck-operator-certified",
    "externalsecrets": "external-secrets-operator",
    "external-secrets-clustersecretstore": "external-secrets-operator",
    "nvidia-gpu-operator": "gpu-operator-certified",
    "koku-metrics-operator": "koku-metrics-operator",
    "nfd-operator": "nfd",
    "node-feature-discovery": "nfd",
    "openshift-pipelines-operator": "openshift-pipelines-operator-rh",
    "openshift-opentelemetry-operator": "opentelemetry-operator",
    "opentelemetry": "opentelemetry-operator",
    "patch-operator": "patch-operator",
    "postgres": "postgresoperator",
    "crunchy-postgres-operator": "postgresoperator",
    "rhods-operator": "rhods-operator",
    "openshift-serverless-operator": "serverless-operator",
    "serverless": "serverless-operator",
    "servicemesh-operator": "servicemeshoperator",
    "strimzi-kafka-operator": "strimzi-cluster-operator",
    "mongodb-operator": "mongodb-operator",
    "authorino-operator": "authorino-operator",
    "certificates": "cert-manager",
    "issuers": "cert-manager",
    "clusterissuer-http01": "cert-manager",
    "nerc-certificate-clusterissuers": "cert-manager",
    "nodenetworkconfigurationpolicies": "kubernetes-nmstate-operator",
}

VERSION_STOP_TOKENS = {"operator", "openshift", "cluster", "certified", "rh", "rhel8"}


# Map a version source tag string to its short badge label shown beside operator boxes.
# Source tags are produced by the multi-strategy version resolver (_build_version_resolver).
def _version_source_badge(source: str) -> str:
    badges = {
        "csv": "CSV",
        "csv-alias": "CSV:ALIAS",
        "csv-normalized": "CSV:NORM",
        "csv-fuzzy": "CSV:FUZZY",
        "subscription-startingcsv": "SUB:STARTINGCSV",
        "subscription-startingcsv-alias": "SUB:STARTINGCSV",
        "subscription-startingcsv-normalized": "SUB:STARTINGCSV",
        "subscription-startingcsv-fuzzy": "SUB:STARTINGCSV",
        "subscription-channel": "SUB:CHANNEL",
        "subscription-channel-alias": "SUB:CHANNEL",
        "subscription-channel-normalized": "SUB:CHANNEL",
        "subscription-channel-fuzzy": "SUB:CHANNEL",
    }
    return badges.get(source, source.upper())


def _version_display(version: str, source: str) -> str:
    if not version:
        return ""
    if source.startswith("subscription-channel"):
        return f"channel {version} [{_version_source_badge(source)}]"
    return f"{version} [{_version_source_badge(source)}]"


def _darken_hex(hex_color: str, factor: float = 0.3) -> str:
    """Darken a hex color by reducing RGB values."""
    hex_color = hex_color.lstrip("#")
    r, g, b = int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)
    r, g, b = max(0, int(r * (1 - factor))), max(0, int(g * (1 - factor))), max(0, int(b * (1 - factor)))
    return f"#{r:02x}{g:02x}{b:02x}"


def _ns_style_for_cluster(bg_fill: str, bg_stroke: str) -> str:
    """Return namespace swimlane style: light background with dark header matching cluster."""
    return f"swimlane;fontStyle=1;fontSize=12;fillColor={bg_fill};strokeColor={bg_stroke};startSize=24;html=1;swimlaneFillColor=#FFFFFF;"


def _add_vertex(root_elem: ET.Element, cell_id: str, parent: str, value: str, style: str, x: int, y: int, width: int, height: int) -> None:
    cell = ET.SubElement(
        root_elem,
        "mxCell",
        {
            "id": cell_id,
            "parent": parent,
            "vertex": "1",
            "value": value,
            "style": style,
        },
    )
    ET.SubElement(
        cell,
        "mxGeometry",
        {
            "x": str(x),
            "y": str(y),
            "width": str(width),
            "height": str(height),
            "as": "geometry",
        },
    )


def _add_edge(root_elem: ET.Element, cell_id: str, parent: str, source: str, target: str, style: str) -> None:
    cell = ET.SubElement(
        root_elem,
        "mxCell",
        {
            "id": cell_id,
            "parent": parent,
            "edge": "1",
            "source": source,
            "target": target,
            "style": style,
        },
    )
    ET.SubElement(
        cell,
        "mxGeometry",
        {
            "relative": "1",
            "as": "geometry",
        },
    )


# Add an invisible 3x3 ellipse inside a lane that serves as a fixed edge target
# for the Internal Route -> cluster ingress arrows. Placed just below the lane header
# so incoming arrows anchor at a stable point regardless of swimlane content changes.
def _add_ingress_anchor(root_elem: ET.Element, next_id: Callable[[], str], parent: str, side: str, lane_width: int) -> str:
    """Add an invisible edge target inside a lane between the header and item boxes."""
    anchor_id = next_id()
    anchor_x = 2 if side == "left" else max(2, lane_width - 5)
    _add_vertex(
        root_elem,
        anchor_id,
        parent,
        "",
        "ellipse;html=1;fillColor=none;strokeColor=none;opacity=0;fillOpacity=0;strokeOpacity=0;",
        anchor_x,
        NS_HEADER_HEIGHT + 4,
        3,
        3,
    )
    return anchor_id


# Render the legend swimlane in the top-left corner of the diagram.
# Contains three columns: (1) example cluster/namespace/item colour guide,
# (2) version source badge reference, (3) security indicator icon guide.
# Column widths for columns 2 and 3 are auto-sized to their longest text entry.
def _add_family_legend(root_elem: ET.Element, next_id, x: int, y: int) -> None:
    def _legend_text_width(value: str) -> int:
        plain = re.sub(r"<[^>]+>", "", value)
        plain = html.unescape(plain)
        return max(120, 20 + (len(plain) * 6))

    version_items = [
        "[CSV] Runtime CSV value",
        "[CSV:ALIAS] Runtime CSV via alias",
        "[SUB:STARTINGCSV] Subscription startingCSV",
        "[SUB:CHANNEL] Subscription channel fallback",
    ]
    security_items = [
        "<font color='#0d47a1'>&#128274;</font> Route TLS (ingress encryption)",
        "<font color='#1b5e20'>&#128737;</font> Service CA (service trust/cert)",
        "<font color='#4a148c'>&#129309;</font> Service Mesh (mesh policy/evidence)",
        "<font color='#0d47a1'>&#10132;</font> Incoming external connection to routed service",
        "<font color='#1a237e'>&#128100; &#128187;</font> External user/client",
        "<font color='#1565c0'>&#128246;</font> Internal Route",
        f"<font color='{DATA_CENTER_STROKE}'>- - -</font> MGHPCC Data Center boundary",
    ]

    col1_x = 12
    col1_w = 220
    col_gap = 18
    col2_w = max(_legend_text_width("Version Source"), *(_legend_text_width(item) for item in version_items))
    col3_w = max(_legend_text_width("Security Indicators"), *(_legend_text_width(item) for item in security_items))
    col2_x = col1_x + col1_w + col_gap
    col3_x = col2_x + col2_w + col_gap
    legend_w = col3_x + col3_w + 20

    legend_id = next_id()
    _add_vertex(
        root_elem,
        legend_id,
        "1",
        "Legend",
        "swimlane;fontStyle=1;fontSize=13;html=1;fontColor=#ffffff;fillColor=#000000;strokeColor=#000000;laneColor=#9e9e9e;swimlaneFillColor=light-dark(#f5f5f5, #121212);startSize=28;",
        x,
        y,
        legend_w,
        260,
    )

    # ──── Column 1: Example cluster, namespace, items description ────
    y_cursor = 36
    
    cluster_bg, cluster_stroke = CLUSTER_COLORS.get("nerc-ocp-prod", ("#e8f5e9", "#2e7d32"))
    _add_vertex(
        root_elem,
        next_id(),
        legend_id,
        "Example cluster",
        f"swimlane;fontStyle=1;fontSize=11;fontColor=#ffffff;html=1;fillColor={cluster_stroke};strokeColor={cluster_stroke};laneColor={cluster_bg};startSize=20;swimlaneFillColor=light-dark({cluster_bg}, #121212);",
        col1_x,
        y_cursor,
        col1_w,
        32,
    )
    y_cursor += 45

    ns_bg, ns_stroke = "#f7fbff", "#5b9bd5"
    _add_vertex(
        root_elem,
        next_id(),
        legend_id,
        "Example namespace",
        f"swimlane;fontStyle=1;fontSize=11;fontColor=#ffffff;html=1;fillColor={ns_stroke};strokeColor={ns_stroke};laneColor={ns_bg};startSize=20;swimlaneFillColor=light-dark({ns_bg}, #121212);",
        col1_x,
        y_cursor,
        col1_w,
        32,
    )
    y_cursor += 45

    _add_vertex(
        root_elem,
        next_id(),
        legend_id,
        "Item boxes represent a mix of operators, app configs, and cluster resources.",
        "rounded=1;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#bdbdbd;fontSize=10;align=left;fontStyle=1;",
        col1_x,
        y_cursor,
        col1_w,
        34,
    )
    y_cursor += 42

    operator_items = [
        ("RedHat", "redhat"),
        ("Community", "community"),
        ("Custom/Other", "custom"),
    ]
    for label, family in operator_items:
        _add_vertex(
            root_elem,
            next_id(),
            legend_id,
            label,
            _family_style(family),
            col1_x,
            y_cursor,
            col1_w,
            22,
        )
        y_cursor += 26

    # ──── Column 2: Version Source ────
    y_cursor = 36
    _add_vertex(
        root_elem,
        next_id(),
        legend_id,
        "Version Source",
        "rounded=1;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#9e9e9e;fontSize=11;fontStyle=1;align=left;",
        col2_x,
        y_cursor,
        col2_w,
        24,
    )
    y_cursor += 30

    for item in version_items:
        _add_vertex(
            root_elem,
            next_id(),
            legend_id,
            item,
            "rounded=1;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#bdbdbd;fontSize=10;align=left;",
            col2_x,
            y_cursor,
            col2_w,
            22,
        )
        y_cursor += 26

    # ──── Column 3: Security Indicators ────
    y_cursor = 36
    _add_vertex(
        root_elem,
        next_id(),
        legend_id,
        "Security Indicators",
        "rounded=1;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#9e9e9e;fontSize=11;fontStyle=1;align=left;",
        col3_x,
        y_cursor,
        col3_w,
        24,
    )
    y_cursor += 30

    for item in security_items:
        _add_vertex(
            root_elem,
            next_id(),
            legend_id,
            item,
            "rounded=1;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#bdbdbd;fontSize=10;align=left;",
            col3_x,
            y_cursor,
            col3_w,
            22,
        )
        y_cursor += 26


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _pack_rows(
    items: list[str],
    lane_width: int = NS_INNER_WIDTH,
    version_lookup: Callable[[str], str] | None = None,
) -> list[list[str]]:
    """Arrange items into rows left-to-right, wrapping when the row would exceed lane_width."""
    rows: list[list[str]] = []
    current_row: list[str] = []
    current_x = 8  # left padding
    for item in items:
        version = version_lookup(item) if version_lookup else ""
        w = _item_width(item, version)
        if current_row and current_x + w > lane_width - 8:  # 8px right margin
            rows.append(current_row)
            current_row = [item]
            current_x = 8 + w + ITEM_H_GAP
        else:
            current_row.append(item)
            current_x += w + ITEM_H_GAP
    if current_row:
        rows.append(current_row)
    return rows


# Compute the display height for a namespace swimlane containing item_count items
# laid out in a two-column row-pack. Uses actual item widths when items list is provided.
def _namespace_height(
    item_count: int,
    items: list[str] | None = None,
    lane_width: int = NS_INNER_WIDTH,
    version_lookup: Callable[[str], str] | None = None,
) -> int:
    if item_count <= 0:
        return NS_HEADER_HEIGHT + (NS_PADDING * 2) + ITEM_HEIGHT
    if items is not None:
        rows = _pack_rows(items, lane_width=lane_width, version_lookup=version_lookup)
        row_count = len(rows)
    else:
        row_count = item_count  # fallback: worst-case one per row
    return NS_HEADER_HEIGHT + (NS_PADDING * 2) + (row_count * ITEM_HEIGHT) + ((row_count - 1) * ITEM_GAP)


def load_version_index(path: Path) -> dict[str, str]:
    """Parse oc get csv output (one CSV name per line, format: pkgname.vX.Y.Z) into {pkg: version}."""
    index: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        # Split at .v<digit> or .DD (digit-starting version without v)
        m = re.search(r'\.(v\d)', line)
        if m:
            pkg, ver = line[:m.start()], line[m.start() + 1:]
        else:
            m2 = re.search(r'\.(\d)', line)
            if m2:
                pkg, ver = line[:m2.start()], line[m2.start() + 1:]
            else:
                pkg, ver = line, ""
        if ver:
            index[pkg] = ver
    return index


def _item_width(name: str, version: str = "v?.?.?", max_width: int = ITEM_MAX_WIDTH) -> int:
    # ~6px per char at 10pt + 8px padding; version shown on second line so max of the two drives width
    longest = max(len(name), len(version))
    estimated = 12 + (longest * 6)
    return max(80, min(max_width, estimated))


def _family_style(family: str) -> str:
    fill, stroke = FAMILY_COLORS.get(family, FAMILY_COLORS["custom"])
    return (
        "rounded=1;whiteSpace=wrap;html=1;"
        f"fillColor={fill};strokeColor={stroke};"
        "fontSize=10;align=left;"
    )


def _security_icons(mechanisms: list[str] | None = None) -> str:
    if not mechanisms:
        return ""
    icons: list[str] = []
    if "route-tls" in mechanisms:
        icons.append("<font color='#0d47a1'>&#128274;</font>")
    if "service-ca" in mechanisms:
        icons.append("<font color='#1b5e20'>&#128737;</font>")
    if "service-mesh" in mechanisms:
        icons.append("<font color='#4a148c'>&#129309;</font>")
    return " ".join(icons)


def _wrap_name(name: str, max_width: int) -> str:
    """Escape name, inserting <br> at the last '-' when the name is too wide for max_width."""
    if "-" in name and 12 + len(name) * 6 > max_width:
        idx = name.rfind("-")
        return _escape(name[:idx]) + "-<br>" + _escape(name[idx + 1:])
    return _escape(name)


def _item_label(name: str, version: str = "", mechanisms: list[str] | None = None, max_width: int = ITEM_MAX_WIDTH) -> str:
    """Label: optional security icons + bold name + optional italic version line."""
    escaped = _wrap_name(name, max_width)
    icons = _security_icons(mechanisms)
    title = f"{icons} <b>{escaped}</b>" if icons else f"<b>{escaped}</b>"
    if not version:
        return title
    ver_escaped = _escape(version)
    return f"{title}<br><i><font color='#aaaaaa'>{ver_escaped}</font></i>"


def _compress_node_ranges(nodes: list[str]) -> str:
    """Compress a list of node names into range notation (e.g., ['ctl-0', 'ctl-1', 'ctl-2'] -> 'ctl[0-2]')."""
    if not nodes:
        return ""
    
    # Group nodes by prefix (e.g., 'ctl-0', 'ctl-1' -> prefix='ctl', indices=[0, 1])
    from collections import defaultdict
    import re
    
    prefix_groups: dict[str, list[int]] = defaultdict(list)
    
    for node in sorted(nodes):
        # Try to extract prefix and numeric suffix: e.g., 'ctl-0' -> ('ctl-', 0) or 'wrk-10' -> ('wrk-', 10)
        match = re.match(r"^([a-z-]+?)(\d+)$", node)
        if match:
            prefix = match.group(1)
            idx = int(match.group(2))
            prefix_groups[prefix].append(idx)
        else:
            # No numeric suffix, just add as-is
            prefix_groups[node].append(-1)
    
    result_parts: list[str] = []
    for prefix in sorted(prefix_groups.keys()):
        indices = sorted(set(prefix_groups[prefix]))
        if indices == [-1]:
            # No numeric suffix
            result_parts.append(prefix.rstrip('-'))
        else:
            # Compress consecutive ranges
            ranges: list[str] = []
            i = 0
            while i < len(indices):
                start = indices[i]
                end = start
                while i + 1 < len(indices) and indices[i + 1] == end + 1:
                    i += 1
                    end = indices[i]
                if start == end:
                    ranges.append(str(start))
                else:
                    ranges.append(f"{start}-{end}")
                i += 1
            result_parts.append(f"{prefix}[{','.join(ranges)}]")
    
    return ", ".join(result_parts)


def _get_cluster_nodes(cluster_name: str, network_hosts_summary: dict[str, Any] | None) -> list[str]:
    """Extract nodes for a given cluster from network_hosts_summary."""
    if not network_hosts_summary:
        return []

    infrastructure = network_hosts_summary.get("infrastructure", {})
    if cluster_name == "weka":
        weka_storage = infrastructure.get("weka_storage", {}) if isinstance(infrastructure, dict) else {}
        nodes = list(weka_storage.get("nodes", [])) + list(weka_storage.get("gateways", []))
        return sorted(set(nodes))
    if cluster_name == "openstack":
        openstack_clusters = infrastructure.get("openstack_clusters", {}) if isinstance(infrastructure, dict) else {}
        nodes: set[str] = set()
        if isinstance(openstack_clusters, dict):
            for cluster_info in openstack_clusters.values():
                if isinstance(cluster_info, dict):
                    nodes.update(cluster_info.get("nodes", []))
        return sorted(nodes)
    if "vlans" not in network_hosts_summary:
        return []
    
    nodes: set[str] = set()
    for vlan_info in network_hosts_summary.get("vlans", []):
        if "clusters" in vlan_info and cluster_name in vlan_info["clusters"]:
            nodes.update(vlan_info["clusters"][cluster_name])
    
    return sorted(nodes)


def _cluster_label(cluster_name: str, rbac_groups: list[list[str]], nodes: list[str] | None = None) -> str:
    """Swimlane header: cluster name + nodes (if provided) | RBAC group list below."""
    escaped = _escape(cluster_name)
    header = f"<font color='#ffffff'>{escaped}"
    
    # Add nodes after cluster name if provided
    if nodes:
        nodes_str = _compress_node_ranges(nodes)
        if nodes_str:
            nodes_escaped = _escape(nodes_str)
            header += f" | <span style='font-size:11px;font-weight:normal;color:#ffffff;'>{nodes_escaped}</span>"
    
    header += "</font>"
    
    if not rbac_groups:
        return header
    
    # Deduplicate groups, show group name; role in parens if not the same text
    seen: set[str] = set()
    parts: list[str] = []
    for group, role in rbac_groups:
        key = group
        if key in seen:
            continue
        seen.add(key)
        label = _escape(group)
        if role and role.lower() != group.lower():
            label += f" ({_escape(role)})"
        parts.append(label)
    groups_line = ", ".join(parts)
    return (
        f"{header}<br>"
        f"<font color='#000000' style='font-size:10px;'>"
        f"<b>Access Groups:</b> <i>{groups_line}</i>"
        f"</font>"
    )


def _cluster_network_details(cluster_name: str, network_hosts_summary: dict[str, Any] | None) -> tuple[str, str]:
    """Return VLAN/subnet strings for a cluster or synthetic infrastructure cluster."""
    if not network_hosts_summary:
        return "vlan ?", "?"

    for vlan_info in network_hosts_summary.get("vlans", []):
        if not isinstance(vlan_info, dict):
            continue
        clusters = vlan_info.get("clusters", {})
        if isinstance(clusters, dict) and cluster_name in clusters:
            vlan_str = f"vlan {vlan_info.get('vlan_id', '?')}"
            subnets = vlan_info.get("subnets", [])
            subnet_str = subnets[0] if subnets else "?"
            return vlan_str, subnet_str
        infrastructure = vlan_info.get("infrastructure", {})
        if cluster_name == "weka" and isinstance(infrastructure, dict) and infrastructure.get("weka"):
            vlan_str = f"vlan {vlan_info.get('vlan_id', '?')}"
            subnets = vlan_info.get("subnets", [])
            subnet_str = subnets[0] if subnets else "?"
            return vlan_str, subnet_str

    infrastructure = network_hosts_summary.get("infrastructure", {})
    if not isinstance(infrastructure, dict):
        return "vlan ?", "?"

    if cluster_name == "weka":
        weka_storage = infrastructure.get("weka_storage", {})
        if isinstance(weka_storage, dict):
            vlans = weka_storage.get("vlans", [])
            subnets = weka_storage.get("subnets", [])
            vlan_str = f"vlan {vlans[0]}" if vlans else "vlan ?"
            subnet_str = subnets[0] if subnets else "?"
            return vlan_str, subnet_str

    if cluster_name == "openstack":
        openstack_clusters = infrastructure.get("openstack_clusters", {})
        if isinstance(openstack_clusters, dict) and openstack_clusters:
            first_cluster = next(iter(openstack_clusters.values()))
            if isinstance(first_cluster, dict):
                vlans = first_cluster.get("vlans", [])
                subnets = first_cluster.get("subnets", [])
                vlan_str = f"vlan {vlans[0]}" if vlans else "vlan ?"
                subnet_str = subnets[0] if subnets else "?"
                return vlan_str, subnet_str

    return "vlan ?", "?"


def _build_infrastructure_clusters(network_hosts_summary: dict[str, Any] | None) -> list[ClusterTopology]:
    """Build synthetic swimlanes for infrastructure systems outside the GitOps topology."""
    if not network_hosts_summary:
        return []
    infrastructure = network_hosts_summary.get("infrastructure", {})
    if not isinstance(infrastructure, dict):
        return []

    clusters: list[ClusterTopology] = []

    openstack_clusters = infrastructure.get("openstack_clusters", {})
    if isinstance(openstack_clusters, dict) and openstack_clusters:
        openstack_apps = sorted(name.replace("_", "-") for name in openstack_clusters)
        clusters.append(
            ClusterTopology(
                cluster="openstack",
                cluster_specific_apps=openstack_apps,
                app_families={app: "custom" for app in openstack_apps},
            )
        )

    weka_storage = infrastructure.get("weka_storage", {})
    if isinstance(weka_storage, dict):
        weka_apps: list[str] = []
        if weka_storage.get("nodes"):
            weka_apps.append("storage-nodes")
        if weka_storage.get("gateways"):
            weka_apps.append("rgw-gateways")
        if weka_apps:
            clusters.append(
                ClusterTopology(
                    cluster="weka",
                    cluster_specific_apps=weka_apps,
                    app_families={app: "custom" for app in weka_apps},
                )
            )

    return clusters


def _infer_group(name: str) -> str:
    """Assign a logical display group for items with no subscription namespace."""
    n = name.lower()
    if n.startswith("machineconfig"):
        return "machineconfigs"
    if n.startswith("nodenetwork"):
        return "nmstate"
    if n.startswith("feature/"):
        return "feature-bundles"
    if n in {"clusterrolebindings", "rolebindings", "rbac", "groups", "resourcequotas"}:
        return "rbac"
    if n.startswith("resourcequotas"):
        return "rbac"
    if n in {"persistentvolumeclaims"} or "storage" in n:
        return "storage"
    if n in {"externalsecrets", "external-secrets-clustersecretstore", "secretstores"}:
        return "external-secrets"
    if n in {"certificates", "issuers", "clusterissuer-http01", "nerc-certificate-clusterissuers"}:
        return "cert-manager"
    if "oauth" in n:
        return "oauth"
    if n in {"consolelinks", "console", "argocd-skip-dryrun", "allow-list-crds",
             "virt-patches", "redhatcop.redhat.io/odf-node-patcher.yaml"}:
        return "cluster-scoped"
    return "other"


def _group_by_namespace(items: list[str], ns_index: dict[str, str]) -> dict[str, list[str]]:
    """Group items by their operator namespace; items without a mapping use pattern-based inference."""
    groups: dict[str, list[str]] = {}
    for item in items:
        ns = ns_index.get(item) or _infer_group(item)
        groups.setdefault(ns, []).append(item)
    return groups


# Build a version resolver closure that tries multiple strategies in priority order:
#   1. Exact CSV match
#   2. VERSION_ALIASES lookup, then CSV
#   3. Token-normalised CSV match
#   4. Fuzzy CSV match (shared-token overlap)
#   5-8. Same four strategies against subscription startingCSV index
#   9-12. Same four strategies against subscription channel index
# Returns a callable (name) -> (version_str, source_tag).
def _build_version_resolver(
    version_index: dict[str, str],
    subscription_startingcsv_index: dict[str, str] | None = None,
    subscription_channel_index: dict[str, str] | None = None,
) -> Callable[[str], tuple[str, str]]:
    sub_start = subscription_startingcsv_index or {}
    sub_channel = subscription_channel_index or {}

    def _normalize_tokens(value: str) -> set[str]:
        tokens = [t for t in re.split(r"[^a-z0-9]+", value.lower()) if t]
        return {t for t in tokens if t not in VERSION_STOP_TOKENS}

    def _resolve_in_index(name: str, index: dict[str, str], source_prefix: str) -> tuple[str, str]:
        if not index:
            return "", "none"

        # Compact-key map used for conservative fuzzy matching.
        compact_candidates: dict[str, list[str]] = {}
        for pkg in index:
            compact = re.sub(r"[^a-z0-9]+", "", pkg.lower())
            compact_candidates.setdefault(compact, []).append(pkg)
        compact_unique = {k: v[0] for k, v in compact_candidates.items() if len(v) == 1}
        token_sets = {pkg: _normalize_tokens(pkg) for pkg in index}

        # 1) Direct name and alias hits.
        if name in index:
            return index[name], source_prefix
        alias_name = VERSION_ALIASES.get(name, name)
        if alias_name in index:
            source = f"{source_prefix}-alias" if alias_name != name else source_prefix
            return index[alias_name], source

        # 2) Compact normalized exact match (dash/underscore differences).
        compact = re.sub(r"[^a-z0-9]+", "", name.lower())
        pkg = compact_unique.get(compact)
        if pkg:
            return index[pkg], f"{source_prefix}-normalized"

        # 3) Token-overlap fuzzy match, only when best hit is unambiguous.
        name_tokens = _normalize_tokens(name)
        if not name_tokens:
            return "", "none"
        best_pkg = ""
        best_score = 0
        tie = False
        for candidate_pkg, candidate_tokens in token_sets.items():
            score = len(name_tokens & candidate_tokens)
            if score > best_score:
                best_score = score
                best_pkg = candidate_pkg
                tie = False
            elif score == best_score and score > 0:
                tie = True
        if best_score >= 2 and not tie:
            return index[best_pkg], f"{source_prefix}-fuzzy"
        return "", "none"

    def _resolve_version(name: str) -> tuple[str, str]:
        # Priority: CSV runtime > subscription startingCSV > subscription channel
        for index, source_prefix in (
            (version_index, "csv"),
            (sub_start, "subscription-startingcsv"),
            (sub_channel, "subscription-channel"),
        ):
            version, source = _resolve_in_index(name, index, source_prefix)
            if version:
                return version, source
        return "", "none"

    return _resolve_version


def _build_version_lookup(
    version_index: dict[str, str],
    subscription_startingcsv_index: dict[str, str] | None = None,
    subscription_channel_index: dict[str, str] | None = None,
) -> Callable[[str], str]:
    resolver = _build_version_resolver(
        version_index,
        subscription_startingcsv_index,
        subscription_channel_index,
    )

    def _lookup_version(name: str) -> str:
        version, _source = resolver(name)
        return version

    return _lookup_version


# Run all topology names through _build_version_resolver and return a structured report
# showing which names were matched, by which strategy, and which were left unmatched.
# The report is written to --version-report-out when that flag is provided.
def build_version_mapping_report(
    summary: TopologySummary,
    version_index: dict[str, str],
    subscription_startingcsv_index: dict[str, str] | None = None,
    subscription_channel_index: dict[str, str] | None = None,
) -> dict[str, object]:
    resolve = _build_version_resolver(
        version_index,
        subscription_startingcsv_index,
        subscription_channel_index,
    )
    names = set(summary.shared_baseline_apps) | set(summary.shared_baseline_components)
    for cluster in summary.clusters:
        names.update(cluster.cluster_specific_apps)
        names.update(cluster.cluster_scope_components)

    mapped_details = []
    unmapped_names = []
    source_counts: dict[str, int] = {}
    for name in sorted(names):
        version, source = resolve(name)
        if version:
            mapped_details.append(
                {
                    "name": name,
                    "version": version,
                    "source": source,
                    "source_tag": _version_source_badge(source),
                }
            )
            source_counts[source] = source_counts.get(source, 0) + 1
        else:
            unmapped_names.append(name)

    mapped_names = [item["name"] for item in mapped_details]
    return {
        "total_names": len(names),
        "mapped_count": len(mapped_names),
        "unmapped_count": len(unmapped_names),
        "mapped_by_source": source_counts,
        "mapped_names": mapped_names,
        "mapped_details": mapped_details,
        "unmapped_names": unmapped_names,
    }


def _add_external_services(
    root_elem: ET.Element,
    next_id: Callable[[], str],
    external_services: dict[str, Any],
    node_refs: dict[str, str],
    data_center_top_y: int | None = None,
) -> list[tuple[int, int, int, int]]:
    """Render optional external service swimlanes and user-defined edges.

    Draws each service as a coloured swimlane above the MGHPCC data-centre boundary.
    Renders directed flow arrows between the node_refs IDs referenced in the flows list.
    Returns a list of (x, y, w, h) bounding rectangles for each service swimlane,
    used by the caller to position user annotation stacks beside them.

    Expected format:
    {
      "services": [
        {
          "id": "aws",
          "name": "AWS",
          "x": 970,
          "y": -190,
          "width": 180,
          "height": 150,
          "header_fill": "#FFB570",
          "header_stroke": "#d79b00",
          "body_fill": "#FFE6CC",
          "app_lane_fill": "#ffe6cc",
          "app_lane_stroke": "#d79b00",
          "items": ["Route53 DNS"]
        }
      ],
      "flows": [
        {
          "source_ref": "service:aws:item:Route53 DNS",
          "target_ref": "gateway:Shared Baseline",
          "target_cluster": "Shared Baseline"
        }
      ]
    }
    """
    bounds: list[tuple[int, int, int, int]] = []
    services = external_services.get("services") if isinstance(external_services, dict) else None
    if not isinstance(services, list):
        services = []

    for service in services:
        if not isinstance(service, dict):
            continue
        service_id = str(service.get("id") or service.get("name") or "external").strip()
        service_name = str(service.get("name") or service_id).strip()
        if not service_name:
            continue

        x = int(service.get("x", 960))
        y = int(service.get("y", -180))
        width = int(service.get("width", 180))
        height = int(service.get("height", 150))
        if data_center_top_y is not None:
            # Keep external services fully above the datacenter top edge.
            y = data_center_top_y - height - 20

        header_fill = str(service.get("header_fill", "#808080"))
        header_stroke = str(service.get("header_stroke", "#000000"))
        body_fill = str(service.get("body_fill", "#E6E6E6"))
        app_lane_fill = str(service.get("app_lane_fill", body_fill))
        app_lane_stroke = str(service.get("app_lane_stroke", header_stroke))

        cluster_id = next_id()
        _add_vertex(
            root_elem,
            cluster_id,
            "1",
            f"<font color='#ffffff'>{_escape(service_name)}</font>",
            (
                "swimlane;fontStyle=1;fontSize=16;html=1;"
                f"fillColor={header_fill};strokeColor={header_stroke};"
                "laneColor=#9e9e9e;startSize=52;"
                f"swimlaneFillColor=light-dark({body_fill}, #121212);fillStyle=solid;"
            ),
            x,
            y,
            width,
            height,
        )
        node_refs[f"service:{service_id}"] = cluster_id

        lane_id = next_id()
        _add_vertex(
            root_elem,
            lane_id,
            cluster_id,
            "apps",
            (
                "swimlane;fontStyle=1;fontSize=12;"
                f"fillColor={app_lane_fill};strokeColor={app_lane_stroke};"
                "startSize=24;html=1;swimlaneFillColor=#FFFFFF;"
            ),
            16,
            58,
            max(40, width - 26),
            max(40, height - 72),
        )
        bounds.append((x, y, width, height))

        items = service.get("items", [])
        if isinstance(items, list):
            x_cursor = 8
            y_cursor = 34
            for raw_item in items:
                if isinstance(raw_item, str):
                    item_name = raw_item.strip()
                elif isinstance(raw_item, dict):
                    item_name = str(raw_item.get("name", "")).strip()
                else:
                    item_name = ""
                if not item_name:
                    continue

                box_width = max(52, min(max(60, width - 36), 12 + len(item_name) * 6))
                if x_cursor + box_width > max(40, width - 16):
                    x_cursor = 8
                    y_cursor += ITEM_HEIGHT + ITEM_GAP

                item_id = next_id()
                _add_vertex(
                    root_elem,
                    item_id,
                    lane_id,
                    f"<b>{_escape(item_name)}</b>",
                    _family_style("custom"),
                    x_cursor,
                    y_cursor,
                    box_width,
                    ITEM_HEIGHT,
                )
                node_refs[f"service:{service_id}:item:{item_name}"] = item_id
                x_cursor += box_width + ITEM_H_GAP

    flows = external_services.get("flows") if isinstance(external_services, dict) else None
    if not isinstance(flows, list):
        flows = []

    for flow in flows:
        if not isinstance(flow, dict):
            continue
        source_ref = str(flow.get("source_ref", "")).strip()
        target_ref = str(flow.get("target_ref", "")).strip()
        if not source_ref or not target_ref:
            continue
        source_id = node_refs.get(source_ref)
        target_id = node_refs.get(target_ref)
        if not source_id or not target_id:
            continue

        target_cluster = str(flow.get("target_cluster", "")).strip()
        stroke = "#0d47a1"
        if target_cluster:
            _fill, cluster_stroke = CLUSTER_COLORS.get(target_cluster, ("#f5f5f5", "#9e9e9e"))
            stroke = cluster_stroke
        stroke = str(flow.get("stroke_color", stroke))
        stroke_width = float(flow.get("stroke_width", 1.5))

        _add_edge(
            root_elem,
            next_id(),
            "1",
            source_id,
            target_id,
            (
                "endArrow=classic;"
                f"strokeColor={stroke};"
                f"strokeWidth={stroke_width};"
                "dashed=1;html=1;edgeStyle=orthogonalEdgeStyle;"
            ),
        )

    return bounds


# Generate the complete draw.io XML string from a TopologySummary.
#
# Parameters:
#   summary                       — full topology from build_topology_summary()
#   version_index                 — {pkg: version} from load_version_index() (optional)
#   subscription_startingcsv_index — {name: version} from subscription_version_indexes() (optional)
#   subscription_channel_index    — {name: channel} from subscription_version_indexes() (optional)
#   encryption_mechanisms         — {name: [mechanism, ...]} from build_encryption_report() (optional)
#   external_services             — parsed external-services.json dict (optional)
#   user_access_profiles          — parsed user-access-profiles.json dict (optional)
#
# Layout strategy:
#   - Clusters are split into LEFT_COLUMN (rendered top-to-bottom) and a right group
#     where large clusters stack vertically and small clusters pack into a two-column grid
#   - The Shared Baseline swimlane is always placed at the top-left
#   - External services and user stacks are positioned above the data-centre boundary
#   - All Internal Route → target and IR → firewall edges are deferred and rendered last
#   - The legend is placed at a fixed position above all content (y = -520)
def build_drawio_xml(
    summary: TopologySummary,
    version_index: dict[str, str] | None = None,
    subscription_startingcsv_index: dict[str, str] | None = None,
    subscription_channel_index: dict[str, str] | None = None,
    encryption_mechanisms: dict[str, list[str]] | None = None,
    external_services: dict[str, Any] | None = None,
    user_access_profiles: dict[str, Any] | None = None,
    network_hosts_summary: dict[str, Any] | None = None,
) -> str:
    _ver: dict[str, str] = version_index or {}
    _enc: dict[str, list[str]] = encryption_mechanisms or {}
    _resolve_version = _build_version_resolver(
        _ver,
        subscription_startingcsv_index,
        subscription_channel_index,
    )

    def _lookup_version(name: str) -> str:
        version, _source = _resolve_version(name)
        return version

    def _lookup_version_display(name: str) -> str:
        version, source = _resolve_version(name)
        return _version_display(version, source)

    root = ET.Element(
        "mxGraphModel",
        {
            "dx": "1200",
            "dy": "800",
            "grid": "1",
            "gridSize": "10",
            "guides": "1",
            "tooltips": "1",
            "connect": "1",
            "arrows": "1",
            "fold": "1",
            "page": "1",
            "pageScale": "1",
            "pageWidth": "2200",
            "pageHeight": "2600",
            "background": "#ffffff",
            "math": "0",
            "shadow": "0",
        },
    )
    root_elem = ET.SubElement(root, "root")
    ET.SubElement(root_elem, "mxCell", {"id": "0"})
    ET.SubElement(root_elem, "mxCell", {"id": "1", "parent": "0"})

    element_id = 2
    gateway_overlay_edges: list[tuple[str, str, str, str]] = []
    pending_user_boxes: list[tuple[str, str, str, str, str]] = []  # (cluster_name, role, user_type, fill, stroke)
    firewall_overlay_edges: list[tuple[str, str]] = []  # (ir_id, stroke)

    def next_id() -> str:
        nonlocal element_id
        element_id += 1
        return str(element_id)

    ns_index = summary.component_namespaces

    profiles = user_access_profiles if isinstance(user_access_profiles, dict) else {}

    def _user_profile_for_cluster(cluster_name: str) -> tuple[str, str]:
        users = profiles.get("users") if isinstance(profiles, dict) else None
        if not isinstance(users, list):
            return "External User", "non-privileged"
        for entry in users:
            if not isinstance(entry, dict):
                continue
            clusters = entry.get("clusters", [])
            if not isinstance(clusters, list):
                continue
            if "*" in clusters or cluster_name in clusters:
                role = str(entry.get("role", "External User"))
                user_type = str(entry.get("type", "non-privileged"))
                return role, user_type
        return "External User", "non-privileged"

    def _user_label(role: str, user_type: str, icon_color: str = "#1a237e") -> str:
        role_txt = _escape(role)
        type_txt = _escape(user_type)
        return (
            f"<font color='{icon_color}'>&#128100; &#128187;</font> "
            f"<b>{role_txt}</b><div>({type_txt} user)</div>"
        )

    def _add_ingress_chain(
        cluster_name: str,
        cluster_x: int,
        cluster_y: int,
        cluster_w: int,
        side: str,
        route_target_ids: list[str],
        flow_stroke: str,
        cluster_fill: str = "#ffffff",
        network_hosts_summary: dict[str, Any] | None = None,
    ) -> str | None:
        if not route_target_ids:
            return None

        ir_w, ir_h = 64, 56  # Increased height for two-line diamond
        ir_overlap = ir_w // 2
        role, user_type = _user_profile_for_cluster(cluster_name)
        pending_user_boxes.append((cluster_name, role, user_type, cluster_fill, flow_stroke))

        # Internal route positioned toward the diagram center
        if side == "left":
            ir_x = cluster_x - ir_overlap
        else:
            ir_x = cluster_x + cluster_w - ir_overlap

        ir_y = max(4, cluster_y)

        # Lookup VLAN + subnet from network_hosts_summary
        vlan_str = "vlan ?"
        subnet_str = "?"
        if network_hosts_summary and "vlans" in network_hosts_summary:
            for vlan_info in network_hosts_summary["vlans"]:
                if "clusters" in vlan_info and cluster_name in vlan_info["clusters"]:
                    vlan_str = f"vlan {vlan_info['vlan_id']}"
                    subnets = vlan_info.get("subnets", [])
                    if subnets:
                        subnet_str = subnets[0]
                    break

        gateway_id = next_id()
        _add_vertex(
            root_elem,
            gateway_id,
            "1",
            (
                "<div style='font-size:9px;font-weight:bold;line-height:1.2;'>"
                f"{html.escape(vlan_str)}<br>{html.escape(subnet_str)}"
                "</div>"
            ),
            f"rhombus;perimeter=rhombusPerimeter;whiteSpace=wrap;html=1;fillColor={cluster_fill};strokeColor={flow_stroke};fontSize=9;align=center;verticalAlign=middle;",
            ir_x,
            ir_y,
            ir_w,
            ir_h,
        )

        firewall_overlay_edges.append((gateway_id, flow_stroke))
        for target_id in route_target_ids:
            gateway_overlay_edges.append((gateway_id, target_id, flow_stroke, side))
        return gateway_id

    def _ns_two_col_height(items: list[str], ns_lane_width: int) -> int:
        """Height of two-column namespace layout using greedy bin-packing."""
        if not items:
            return 0
        groups = _group_by_namespace(items, ns_index)
        col_heights = [0, 0]
        for ns_name in sorted(groups):
            ns_items = groups[ns_name]
            h = _namespace_height(
                len(ns_items),
                ns_items,
                lane_width=ns_lane_width,
                version_lookup=_lookup_version_display,
            )
            col = 0 if col_heights[0] <= col_heights[1] else 1
            col_heights[col] += h + NS_GAP
        return max(0, max(col_heights) - NS_GAP)

    def _render_ns_boxes(
        parent_id: str,
        items: list[str],
        families: dict[str, str],
        cluster_name: str,
        node_refs: dict[str, str],
        y_start: int,
        cluster_fill: str,
        cluster_stroke: str,
        ns_lane_width: int,
        ns_col_offsets: tuple[int, int],
        ingress_side: str,
        route_target_ids: list[str] | None = None,
    ) -> int:
        """Render per-namespace swimlanes in two columns using greedy bin-packing.

        Returns total height consumed.
        """
        ns_style = _ns_style_for_cluster(cluster_fill, cluster_stroke)

        if not items:
            return 0

        groups = _group_by_namespace(items, ns_index)
        col_items: list[list[tuple[str, list[str]]]] = [[], []]
        col_heights = [0, 0]
        for ns_name in sorted(groups):
            ns_items = groups[ns_name]
            h = _namespace_height(
                len(ns_items),
                ns_items,
                lane_width=ns_lane_width,
                version_lookup=_lookup_version_display,
            )
            col = 0 if col_heights[0] <= col_heights[1] else 1
            col_items[col].append((ns_name, ns_items))
            col_heights[col] += h + NS_GAP

        x_offsets = [ns_col_offsets[0], ns_col_offsets[1]]
        for col in range(2):
            y_cursor = y_start
            for ns_name, ns_items in col_items[col]:
                ns_id = next_id()
                h = _namespace_height(
                    len(ns_items),
                    ns_items,
                    lane_width=ns_lane_width,
                    version_lookup=_lookup_version_display,
                )
                _add_vertex(root_elem, ns_id, parent_id, ns_name, ns_style, x_offsets[col], y_cursor, ns_lane_width, h)
                item_y = NS_HEADER_HEIGHT + NS_PADDING
                has_route_tls = False
                rows = _pack_rows(ns_items, lane_width=ns_lane_width, version_lookup=_lookup_version_display)
                for row in rows:
                    item_x = 8
                    for comp in row:
                        ver = _lookup_version_display(comp)
                        mechanisms = _enc.get(comp, [])
                        family = families.get(comp, "custom")
                        w = _item_width(comp, ver, max_width=ns_lane_width - 8)
                        node_id = next_id()
                        _add_vertex(
                            root_elem, node_id, ns_id,
                            _item_label(comp, ver, mechanisms, max_width=ns_lane_width - 8), _family_style(family),
                            item_x, item_y, w, ITEM_HEIGHT,
                        )
                        node_refs.setdefault(f"cluster:{cluster_name}:component:{comp}", node_id)
                        node_refs.setdefault(f"component:{comp}", node_id)
                        if "route-tls" in mechanisms:
                            has_route_tls = True
                        item_x += w + ITEM_H_GAP
                    item_y += ITEM_HEIGHT + ITEM_GAP
                if has_route_tls and route_target_ids is not None:
                    route_target_ids.append(
                        _add_ingress_anchor(root_elem, next_id, ns_id, ingress_side, ns_lane_width)
                    )
                y_cursor += h + NS_GAP

        return max(0, max(col_heights) - NS_GAP)

    def _layout_profile(scope_components: list[str]) -> tuple[int, int, int, tuple[int, int]]:
        groups = _group_by_namespace(scope_components, ns_index)
        nested_swimlanes = 1 + (len(groups) if groups else 1)  # apps + namespace lanes
        if nested_swimlanes < COMPACT_NESTED_SWIMLANE_THRESHOLD:
            return COMPACT_CLUSTER_WIDTH, COMPACT_APP_LANE_WIDTH, COMPACT_NS_LANE_WIDTH, (16, 224)
        return FULL_CLUSTER_WIDTH, FULL_APP_LANE_WIDTH, FULL_NS_LANE_WIDTH, (16, 454)

    left_y = 40
    right_y = 40
    cluster_gap = 40
    right_compact_x = (960, 1450)
    right_compact_row_y = 40
    right_compact_col = 0
    right_compact_row_height = 0

    def _right_compact_next_y() -> int:
        if right_compact_col == 1:
            return right_compact_row_y + right_compact_row_height + cluster_gap
        return right_compact_row_y

    node_refs: dict[str, str] = {}
    cluster_bounds: list[tuple[int, int, int, int]] = []

    # ── Shared Baseline ──────────────────────────────────────────────────────
    baseline_name = "Shared Baseline"
    baseline_apps = list(summary.shared_baseline_apps)
    baseline_components = list(summary.shared_baseline_components)
    baseline_comp_families = summary.shared_baseline_component_families
    fill, stroke = CLUSTER_COLORS[baseline_name]

    # Always use compact (half width) layout for Shared Baseline
    baseline_w = COMPACT_CLUSTER_WIDTH
    baseline_app_lane_w = COMPACT_APP_LANE_WIDTH
    baseline_ns_lane_w = COMPACT_NS_LANE_WIDTH
    baseline_ns_offsets = (16, 224)
    baseline_apps_h = _namespace_height(
        len(baseline_apps),
        baseline_apps,
        lane_width=baseline_app_lane_w,
        version_lookup=_lookup_version_display,
    )
    baseline_ns_h = _ns_two_col_height(baseline_components, baseline_ns_lane_w)
    baseline_ns_section_h = (NS_GAP + baseline_ns_h) if baseline_ns_h > 0 else 0
    baseline_height = 46 + baseline_apps_h + baseline_ns_section_h + 8

    baseline_x = 20
    baseline_y = left_y
    left_y += baseline_height + cluster_gap

    baseline_id = next_id()
    _add_vertex(
        root_elem,
        baseline_id,
        "1",
        baseline_name,
        f"swimlane;fontStyle=1;fontSize=16;html=1;fillColor={stroke};strokeColor={stroke};laneColor={stroke};startSize=36;swimlaneFillColor=light-dark({fill}, #121212);",
        baseline_x,
        baseline_y,
        baseline_w,
        baseline_height,
    )

    apps_ns_id = next_id()
    _add_vertex(
        root_elem,
        apps_ns_id,
        baseline_id,
        "apps",
        _ns_style_for_cluster(fill, stroke),
        16,
        46,
        baseline_app_lane_w,
        baseline_apps_h,
    )
    baseline_route_targets: list[str] = []
    baseline_has_route_tls = False
    item_y = NS_HEADER_HEIGHT + NS_PADDING
    for row in _pack_rows(baseline_apps or ["(none)"], lane_width=baseline_app_lane_w, version_lookup=_lookup_version_display):
        item_x = 8
        for app in row:
            ver = _lookup_version_display(app)
            mechanisms = _enc.get(app, [])
            w = _item_width(app, ver, max_width=baseline_app_lane_w - 8)
            node_id = next_id()
            _add_vertex(
                root_elem,
                node_id,
                apps_ns_id,
                _item_label(app, ver, mechanisms, max_width=baseline_app_lane_w - 8),
                _family_style("custom"),
                item_x,
                item_y,
                w,
                ITEM_HEIGHT,
            )
            node_refs.setdefault(f"cluster:{baseline_name}:component:{app}", node_id)
            node_refs.setdefault(f"component:{app}", node_id)
            if "route-tls" in mechanisms:
                baseline_has_route_tls = True
            item_x += w + ITEM_H_GAP
        item_y += ITEM_HEIGHT + ITEM_GAP

    if baseline_has_route_tls:
        baseline_route_targets.append(
            _add_ingress_anchor(root_elem, next_id, apps_ns_id, "right", baseline_app_lane_w)
        )

    if baseline_components:
        _render_ns_boxes(
            baseline_id,
            baseline_components,
            baseline_comp_families,
            baseline_name,
            node_refs,
            46 + baseline_apps_h + NS_GAP,
            fill,
            stroke,
            baseline_ns_lane_w,
            baseline_ns_offsets,
            "right",
            baseline_route_targets,
        )

    gateway_id = _add_ingress_chain(
        baseline_name,
        baseline_x,
        baseline_y,
        baseline_w,
        "right",
        baseline_route_targets,
        stroke,
        cluster_fill=fill,
        network_hosts_summary=network_hosts_summary,
    )
    if gateway_id is not None:
        node_refs[f"gateway:{baseline_name}"] = gateway_id

    cluster_bounds.append((baseline_x, baseline_y, baseline_w, baseline_height))

    # ── Per-cluster swimlanes ────────────────────────────────────────────────
    prod_bottom_y: int | None = None
    cluster_by_name = {cluster.cluster: cluster for cluster in summary.clusters}
    for infra_cluster in _build_infrastructure_clusters(network_hosts_summary):
        cluster_by_name.setdefault(infra_cluster.cluster, infra_cluster)
    ordered_cluster_names: list[str] = []
    for name in LEFT_CLUSTER_ORDER + RIGHT_CLUSTER_ORDER:
        if name in cluster_by_name and name not in ordered_cluster_names:
            ordered_cluster_names.append(name)
    for name in sorted(cluster_by_name):
        if name not in ordered_cluster_names:
            ordered_cluster_names.append(name)

    for cluster_name in ordered_cluster_names:
        cluster = cluster_by_name[cluster_name]
        fill, stroke = CLUSTER_COLORS.get(cluster.cluster, ("#f5f5f5", "#9e9e9e"))
        column = "left" if cluster.cluster in LEFT_COLUMN else "right"

        apps = list(cluster.cluster_specific_apps)
        scope_components = list(cluster.cluster_scope_components)
        cluster_w, app_lane_w, ns_lane_w, ns_col_offsets = _layout_profile(scope_components)

        apps_h = _namespace_height(
            len(apps),
            apps,
            lane_width=app_lane_w,
            version_lookup=_lookup_version_display,
        )
        ns_h = _ns_two_col_height(scope_components, ns_lane_w)
        ns_section_h = (NS_GAP + ns_h) if ns_h > 0 else 0
        height = 58 + apps_h + ns_section_h + 8

        if column == "left":
            x = 20
            y = left_y
            left_y += height + cluster_gap
        elif cluster_w == COMPACT_CLUSTER_WIDTH:
            if right_compact_col == 0:
                right_compact_row_y = max(right_compact_row_y, right_y)
            if right_compact_col == 0:
                x = right_compact_x[0]
                y = right_compact_row_y
                right_compact_row_height = height
                right_compact_col = 1
            else:
                x = right_compact_x[1]
                y = right_compact_row_y
                right_compact_row_height = max(right_compact_row_height, height)
                right_compact_row_y += right_compact_row_height + cluster_gap
                right_compact_col = 0
                right_compact_row_height = 0
        else:
            right_y = max(right_y, _right_compact_next_y())
            x = 960
            y = right_y
            right_y += height + cluster_gap

        cluster_id = next_id()
        cluster_nodes = _get_cluster_nodes(cluster.cluster, network_hosts_summary)
        _add_vertex(
            root_elem,
            cluster_id,
            "1",
            _cluster_label(cluster.cluster, cluster.rbac_groups, cluster_nodes),
            f"swimlane;fontStyle=1;fontSize=16;html=1;fillColor={stroke};strokeColor={stroke};laneColor={stroke};startSize=52;swimlaneFillColor=light-dark({fill}, #121212);",
            x,
            y,
            cluster_w,
            height,
        )

        apps_ns_id = next_id()
        _add_vertex(root_elem, apps_ns_id, cluster_id, "apps", _ns_style_for_cluster(fill, stroke), 16, 58, app_lane_w, apps_h)
        route_targets: list[str] = []
        apps_has_route_tls = False
        item_y = NS_HEADER_HEIGHT + NS_PADDING
        for row in _pack_rows(apps or ["(none)"], lane_width=app_lane_w, version_lookup=_lookup_version_display):
            item_x = 8
            for app in row:
                ver = _lookup_version_display(app)
                mechanisms = _enc.get(app, [])
                family = cluster.app_families.get(app, "custom")
                w = _item_width(app, ver, max_width=app_lane_w - 8)
                node_id = next_id()
                _add_vertex(
                    root_elem,
                    node_id,
                    apps_ns_id,
                    _item_label(app, ver, mechanisms, max_width=app_lane_w - 8),
                    _family_style(family),
                    item_x,
                    item_y,
                    w,
                    ITEM_HEIGHT,
                )
                node_refs.setdefault(f"cluster:{cluster.cluster}:component:{app}", node_id)
                node_refs.setdefault(f"component:{app}", node_id)
                if "route-tls" in mechanisms:
                    apps_has_route_tls = True
                item_x += w + ITEM_H_GAP
            item_y += ITEM_HEIGHT + ITEM_GAP

        chain_side = "right" if column == "left" else "left"  # center-facing
        if apps_has_route_tls:
            route_targets.append(
                _add_ingress_anchor(root_elem, next_id, apps_ns_id, chain_side, app_lane_w)
            )

        if scope_components:
            _render_ns_boxes(
                cluster_id,
                scope_components,
                cluster.cluster_scope_component_families,
                cluster.cluster,
                node_refs,
                58 + apps_h + NS_GAP,
                fill,
                stroke,
                ns_lane_w,
                ns_col_offsets,
                chain_side,
                route_targets,
            )

        gateway_id = _add_ingress_chain(
            cluster.cluster,
            x,
            y,
            cluster_w,
            chain_side,
            route_targets,
            stroke,
            cluster_fill=fill,
            network_hosts_summary=network_hosts_summary,
        )
        if gateway_id is not None:
            node_refs[f"gateway:{cluster.cluster}"] = gateway_id

        cluster_bounds.append((x, y, cluster_w, height))
        if cluster.cluster == "nerc-ocp-prod":
            prod_bottom_y = y + height

    if cluster_bounds:
        min_x = min(x for x, _y, _w, _h in cluster_bounds) - DATA_CENTER_PAD_LEFT
        min_y = min(y for _x, y, _w, _h in cluster_bounds) - DATA_CENTER_PAD_TOP
        max_x = max(x + w for x, _y, w, _h in cluster_bounds) + DATA_CENTER_PAD_RIGHT
        max_y = max(y + h for _x, y, _w, h in cluster_bounds) + DATA_CENTER_PAD_BOTTOM
        boundary_id = next_id()
        _add_vertex(
            root_elem,
            boundary_id,
            "1",
            "",
            f"rounded=0;whiteSpace=wrap;html=1;fillColor=none;dashed=1;strokeColor={DATA_CENTER_STROKE};strokeWidth=4;glass=0;shadow=0;backgroundOutline=1;pointerEvents=0;movable=0;resizable=0;editable=0;deletable=0;",
            min_x,
            min_y,
            max_x - min_x,
            max_y - min_y,
        )
        _add_vertex(
            root_elem,
            next_id(),
            "1",
            "<b>MGHPCC Data Center</b>",
            f"text;html=1;strokeColor=none;fillColor=none;align=left;verticalAlign=top;fontSize=16;fontStyle=1;fontColor={DATA_CENTER_STROKE};pointerEvents=0;movable=0;resizable=0;editable=0;deletable=0;",
            min_x + 10,
            min_y + 8,
            260,
            24,
        )

        service_bounds: list[tuple[int, int, int, int]] = []
        if external_services:
            service_bounds = _add_external_services(
                root_elem,
                next_id,
                external_services,
                node_refs,
                data_center_top_y=min_y,
            )

        fw_w, fw_h = 140, 40
        fw_x = (min_x + max_x) // 2 - fw_w // 2
        fw_y = min_y - fw_h // 2
        firewall_id = next_id()
        _add_vertex(
            root_elem,
            firewall_id,
            "1",
            "&#128293; <b>Firewall</b>",
            "rounded=1;whiteSpace=wrap;html=1;fillColor=#f8cecc;strokeColor=#b85450;fontSize=12;align=center;fontColor=#b85450;",
            fw_x,
            fw_y,
            fw_w,
            fw_h,
        )
        node_refs["firewall"] = firewall_id

        # Render user stacks near external services: privileged on left, non-privileged on right.
        if pending_user_boxes:
            user_w, user_h = 150, 44
            user_gap = 10

            priv_users: list[tuple[str, str, str, str, str]] = []
            nonpriv_users: list[tuple[str, str, str, str, str]] = []
            for entry in pending_user_boxes:
                _cname, _role, user_type, _ufill, _ustroke = entry
                user_type_l = user_type.lower()
                is_nonpriv = "non" in user_type_l and "priv" in user_type_l
                if is_nonpriv:
                    nonpriv_users.append(entry)
                else:
                    priv_users.append(entry)

            if service_bounds:
                ext_left = min(x for x, _y, _w, _h in service_bounds)
                ext_top = min(y for _x, y, _w, _h in service_bounds)
                ext_right = max(x + w for x, _y, w, _h in service_bounds)
                priv_x = ext_left - user_w - 28
                nonpriv_x = ext_right + 28
                max_stack = max(len(priv_users), len(nonpriv_users), 1)
                stack_height = (max_stack * user_h) + ((max_stack - 1) * user_gap)
                user_base_y = min(ext_top, min_y - stack_height - 20)
            else:
                priv_x = min_x + 20
                nonpriv_x = max_x - user_w - 20
                user_base_y = min_y - user_h - 20

            for users, x_pos in ((priv_users, priv_x), (nonpriv_users, nonpriv_x)):
                y_pos = user_base_y
                for cname, role, user_type, ufill, ustroke in users:
                    uid = next_id()
                    _add_vertex(
                        root_elem,
                        uid,
                        "1",
                        _user_label(role, user_type, icon_color=ustroke),
                        f"rounded=1;whiteSpace=wrap;html=1;fillColor={ufill};strokeColor={ustroke};fontSize=11;align=center;",
                        x_pos,
                        y_pos,
                        user_w,
                        user_h,
                    )
                    node_refs[f"external-user:{cname}"] = uid
                    y_pos += user_h + user_gap
    elif external_services:
        _add_external_services(root_elem, next_id, external_services, node_refs, data_center_top_y=None)

    # Render gateway-to-target flows last so these edges stay above swimlane shapes.
    for source_id, target_id, stroke, side in gateway_overlay_edges:
        source_exit = "exitX=0.5;exitY=1;exitPerimeter=1;"
        if side == "left":
            target_entry = "entryX=0;entryY=0.5;entryPerimeter=1;"
        else:
            target_entry = "entryX=1;entryY=0.5;entryPerimeter=1;"
        _add_edge(
            root_elem,
            next_id(),
            "1",
            source_id,
            target_id,
            (
                "endArrow=classic;"
                f"strokeColor={stroke};"
                "strokeWidth=1.5;"
                "dashed=1;html=1;edgeStyle=orthogonalEdgeStyle;"
                f"{source_exit}{target_entry}"
            ),
        )

    # Render Internal Route → Firewall dashed edges
    firewall_id_ref = node_refs.get("firewall")
    if firewall_id_ref:
        # Spread firewall connections down both side edges so they do not stack
        # into the same orthogonal route before reaching the firewall.
        num_edges = len(firewall_overlay_edges)
        for idx, (ir_id, ir_stroke) in enumerate(firewall_overlay_edges):
            # Alternate left/right side entry and distribute vertically from near
            # the top to near the bottom so each edge has its own visible landing.
            entry_x = 0.0 if idx % 2 == 0 else 1.0
            side_index = idx // 2
            side_count = max((num_edges + 1) // 2, 1)
            entry_y = 0.20 + (side_index / max(side_count - 1, 1)) * 0.60 if side_count > 1 else 0.50
            _add_edge(
                root_elem,
                next_id(),
                "1",
                ir_id,
                firewall_id_ref,
                (
                    "endArrow=classic;"
                    f"strokeColor={ir_stroke};"
                    "strokeWidth=1.5;"
                    "dashed=1;html=1;edgeStyle=orthogonalEdgeStyle;"
                    "exitX=0.5;exitY=1;exitPerimeter=1;"
                    f"entryX={entry_x};entryY={entry_y};entryPerimeter=1;"
                ),
            )

    _add_family_legend(root_elem, next_id, 20, -520)

    return ET.tostring(root, encoding="unicode")
