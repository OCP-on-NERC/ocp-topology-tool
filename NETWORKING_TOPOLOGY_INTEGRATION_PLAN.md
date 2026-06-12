# Plan: Incorporate Networking & Bare Metal Info into ocp-topology-tool

## TL;DR
Add VLAN/subnet/node inventory data to `ocp-topology-tool`:
1. Create `data/network-hosts-summary.json` (shipped reference of VLAN→subnet→nodes mapping from ansible-dhcp-vars.yml)
2. Rename runtime output `network-report.json` → `operator-network-report.json` (clarifies it's about operator network exposure, not infrastructure networking)
3. Update draw.io generation to display:
   - Cluster name with nodes (e.g., "nerc-ocp-prod | ctl[0-2], wrk[0-89], weka-rgw[0-4]")
   - Internal Route boxes: diamond shape with VLAN + subnet (no "Internal Route" label)
4. Fix firewall connection lines to avoid overlap: stagger entry points vertically on firewall bottom
5. Add infrastructure-level swimlanes (Weka, OpenStack, NERC admin servers) at top, same level as small clusters

## Previous Discoveries
- **Repositories**: nerc-ansible/ansible-dhcp-vars.yml contains MAC+IP+hostname reservations for all nodes
- **VLANs**: 8 main VLANs (2170 OBM, 2172-2177 cluster admin/storage, 2180 prod public)
- **Clusters analyzed**: nerc-ocp-infra, nerc-ocp-obs, nerc-ocp-test (legacy + new), nerc-ocp-prod (shift), hypershift workers, weka storage, openstack/nerc-shift clusters
- **draw.io generation**: Python code in `src/ocp_topology_tool/drawio.py` (~1600 lines); swimlanes use pool/lane structure; firewall lines currently all exit/entry at bottom center

## Design Decisions
1. **File storage**: `network-hosts-summary.json` in `data/` (shipped); `operator-network-report.json` in `out/` (generated)
2. **Node abbreviation**: Range format with count (e.g., `wrk[0-89] (90)`, `weka-rgw[0-4] (5)`)
3. **Infrastructure swimlanes**: Individual top-level swimlanes at cluster level, positioned near small clusters at top
4. **Firewall connection routing**: Stagger entry points vertically (different y per route line) on firewall bottom to prevent overlap

## Steps

### Phase 1: Data Integration (Parse & Structure)

1. **Create `data/network-hosts-summary.json`**
   - Schema: Array of VLAN objects, each with: vlan_id, subnets (array), cluster_associations (array), nodes_per_cluster (dict), notes
   - Populate from ansible-dhcp-vars.yml + nerc-dns-main deprecated VLAN files (canonical source)
   - File structure:
     ```json
     {
       "vlans": [
         {
           "vlan_id": 2170,
           "subnets": ["10.30.0.0/24"],
           "gateway": "10.30.0.1",
           "mtu": 1500,
           "clusters": {
             "nerc-ocp-infra": ["ctl-0", "ctl-1", "ctl-2"],
             "nerc-ocp-prod": ["ctl-0", "ctl-1", "ctl-2"],
             "nerc-ocp-test": ["ctl-0", "ctl-1", "ctl-2", "wrk-0", "wrk-1", "...", "wrk-10"],
             "nerc-ocp-obs": ["ctl-0", "ctl-1", "ctl-2"]
           },
           "notes": "OBM/BMC network for all clusters"
         },
         {
           "vlan_id": 2172,
           "subnets": ["10.30.6.0/23"],
           "gateway": "10.30.6.1",
           "mtu": 1500,
           "clusters": {
             "nerc-ocp-prod": ["ctl-0", "ctl-1", "ctl-2", "wrk-0", "wrk-1", "...", "wrk-128"]
           },
           "notes": "nerc-ocp-prod admin/node network"
         },
         {
           "vlan_id": 2173,
           "subnets": ["10.30.10.0/23"],
           "gateway": "10.30.10.1",
           "mtu": 9000,
           "clusters": {
             "nerc-ocp-prod": ["ctl-0", "ctl-1", "ctl-2", "wrk-0", "wrk-1", "...", "wrk-128"]
           },
           "infrastructure": {
             "weka": ["weka-0", "weka-1", "...", "weka-5", "weka-rgw-0", "weka-rgw-1", "...", "weka-rgw-4"]
           },
           "notes": "nerc-ocp-prod storage + Weka storage cluster (MTU 9000)"
         },
         {
           "vlan_id": 2174,
           "subnets": ["10.30.8.0/24"],
           "gateway": "10.30.8.1",
           "mtu": 1500,
           "clusters": {
             "nerc-ocp-test": ["ctl-0", "ctl-1", "ctl-2", "wrk-0", "wrk-1", "...", "wrk-10"],
             "hypershift": ["wrk-72", "wrk-73", "...", "wrk-84"]
           },
           "notes": "nerc-ocp-test admin + hypershift workers"
         },
         {
           "vlan_id": 2175,
           "subnets": ["10.30.12.0/24"],
           "gateway": "10.30.12.1",
           "mtu": 9000,
           "clusters": {
             "nerc-ocp-test": ["ctl-0", "ctl-1", "ctl-2", "wrk-0", "wrk-1", "...", "wrk-10"],
             "hypershift": ["wrk-72", "wrk-73", "...", "wrk-84"]
           },
           "notes": "nerc-ocp-test storage (MTU 9000)"
         },
         {
           "vlan_id": 2176,
           "subnets": ["10.30.9.0/24"],
           "gateway": "10.30.9.1",
           "mtu": 1500,
           "clusters": {
             "nerc-ocp-infra": ["ctl-0", "ctl-1", "ctl-2", "wrk-0", "wrk-1", "wrk-2"],
             "nerc-ocp-obs": ["ctl-0", "ctl-1", "ctl-2", "wrk-0", "wrk-1", "wrk-2"]
           },
           "notes": "nerc-ocp-infra + nerc-ocp-obs admin network"
         },
         {
           "vlan_id": 2177,
           "subnets": ["10.30.13.0/24"],
           "gateway": "10.30.13.1",
           "mtu": 9000,
           "clusters": {
             "nerc-ocp-infra": ["ctl-0", "ctl-1", "ctl-2", "wrk-0", "wrk-1", "wrk-2"],
             "nerc-ocp-obs": ["ctl-0", "ctl-1", "ctl-2", "wrk-0", "wrk-1", "wrk-2"]
           },
           "notes": "nerc-ocp-infra + nerc-ocp-obs storage (MTU 9000)"
         },
         {
           "vlan_id": 2180,
           "subnets": ["199.94.61.0/24"],
           "gateway": "199.94.61.1",
           "mtu": 1500,
           "clusters": {
             "nerc-ocp-prod": ["ctl-0", "ctl-1", "ctl-2", "wrk-10", "wrk-13", "wrk-14", "wrk-16", "wrk-20", "wrk-21", "wrk-23", "wrk-24", "wrk-26"]
           },
           "notes": "nerc-ocp-prod public network (DNS/gateway disabled)"
         }
       ],
       "infrastructure": {
         "weka_storage": {
           "nodes": ["weka-0", "weka-1", "weka-2", "weka-3", "weka-4", "weka-5"],
           "gateways": ["weka-rgw-0", "weka-rgw-1", "weka-rgw-2", "weka-rgw-3", "weka-rgw-4"],
           "vlans": [2173, 2173],
           "subnets": ["10.30.10.0/23", "10.30.11.0/24"],
           "notes": "Shared storage cluster, dual-homed to prod storage VLANs"
         },
         "openstack_clusters": {
           "nerc_shift_0": {
             "nodes": ["os-ctl-0", "os-ctl-1", "os-ctl-2"],
             "vlans": [2145],
             "subnets": ["10.255.0.0/24"],
             "notes": "Legacy OpenStack deployment"
           },
           "nerc_shift_1": {
             "nodes": ["os-ctl-0", "os-ctl-1", "os-ctl-2"],
             "vlans": [2145],
             "subnets": ["10.255.0.0/24"],
             "notes": "Legacy OpenStack deployment"
           }
         },
         "admin_servers": {
           "nodes": ["nerc-admin02", "nerc-admin03", "nerc-hyp009"],
           "vlans": [2145],
           "subnets": ["10.255.0.0/24"],
           "notes": "Admin/bootstrap infrastructure"
         }
       }
     }
     ```

2. **Update CLI to load & reference network-hosts-summary.json**
   - Add optional `--network-hosts-summary` arg in cli.py (default: `data/network-hosts-summary.json`)
   - Load into TopologySummary or separate NetworkInventory model
   - Make accessible to drawio.py for enrichment

### Phase 2: Rename & Clarify Network Report (Code Changes)

3. **Rename network-report.json → operator-network-report.json**
   - In cli.py: update default output filename
   - Update --network-report-out arg to --operator-network-report-out (keep alias for backward compat)
   - Update network_report.py docstrings & comments to clarify purpose (operator network exposure, not infrastructure)
   - Update USER_DOCS.md & README.md

4. **Create new --network-hosts-report-out arg** (optional, for infrastructure summary output)
   - Output simplified version of network-hosts-summary.json with enriched runtime node counts

### Phase 3: Draw.io Cluster Display Enrichment

5. **Update cluster swimlane headers** — add node/hostname list after cluster name
   - Format: `nerc-ocp-prod | ctl[0-2], wrk[0-128], weka-rgw[0-4]` (pipe-separated, non-bold, smaller font)
   - Parse nodes from network-hosts-summary.json for this cluster
   - Compress to range abbreviations

6. **Update "Access Groups" expansion** (consolidated into Step 5)
   - Node abbreviations now appear directly after cluster name in header
   - No redundant "Nodes:" field needed

7. **Update "Internal Route" box** — display VLAN + subnet in diamond shape
   - Remove "Internal Route" label entirely
   - Change box shape: rectangle → **diamond** (in draw.io style, use `shape=diamond`)
   - Content (two lines):
     ```
     vlan 2172
     10.30.6.0/23
     ```
   - Lookup VLAN & subnet from network-hosts-summary.json
   - Adjust diamond sizing to fit two-line text

### Phase 4: Fix Firewall Connection Line Routing

8. **Analyze current firewall connection layout** (in drawio.py ~line 1544)
   - Current: all routes exit & enter at (0.5, 1) — bottom center
   - Problem: lines may overlap when stacked
   - Solution: stagger entry y-values

9. **Implement staggered firewall entry points** (in drawio.py `_add_ingress_chain()` region)
   - Compute firewall entry y-position for each route based on route index
   - Distribute vertically across firewall bottom (e.g., entry every 20-30 pixels)
   - Update edge style: `entryX` stays ~0.5, but `entryY` varies per route (0.7, 0.75, 0.8, 0.85, 0.9, etc.)
   - Alternative: compute waypoint below firewall and route through waypoint first

### Phase 5: Add Infrastructure Swimlanes

10. **Create infrastructure swimlane structure**
    - New cluster-level swimlane entities (but marked as "infrastructure" type)
    - Three infrastructure swimlanes:
      1. **Weka Storage**: weka-0..5 (data), weka-rgw-0..4 (S3 gateways, dual-homed to prod+storage)
      2. **OpenStack/Shift**: nerc-shift-0 (controllers + worker), nerc-shift-1 (controllers + worker), nerc-admin servers
      3. **NERC Admin Services**: nerc-admin02, nerc-admin03, nerc-hyp009 (hypervisor/PXE bootstrap)
    - Position in top-right area, alongside or above current small clusters (nerc-shift-0, nerc-shift-1, hypershift1)

11. **Extend network-hosts-summary.json** to include infrastructure nodes
    - Add `infrastructure` section with weka, openstack, admin server IPs/VLANs
    - Reference in draw.io generation

12. **Connect infrastructure to appropriate internal routes/firewall**
    - Draw.io edges from weka pools to prod internal route (storage traffic classification)
    - Draw.io edges from admin servers to infra/prod internal routes
    - Understand VLAN routing: weka on 2173/2173 (prod storage), admin on 2145 (openstack)

### Phase 6: Code Implementation Details

**Files to modify:**

| File | Changes |
|---|---|
| `data/network-hosts-summary.json` | NEW: VLAN inventory reference data |
| `src/ocp_topology_tool/cli.py` | Add --network-hosts-summary, --operator-network-report-out args; rename network-report-out |
| `src/ocp_topology_tool/drawio.py` | Cluster headers: add nodes; Internal Route box: diamond shape (VLAN + subnet); Firewall edges: stagger entry points |
| `src/ocp_topology_tool/models.py` | Add NetworkHostsSummary dataclass (or extend TopologySummary) |
| `src/ocp_topology_tool/network_report.py` | Rename `network_report.json` references; add docstring clarification |
| `README.md` | Document new args, network-hosts-summary.json purpose |
| `USER_DOCS.md` | Document new diagram features (VLAN labels, node abbreviations) |

### Phase 7: Verification

13. **Run ocp-topology CLI** with new arguments
    - Test: `ocp-topology --config-repo nerc-ocp-config --apps-repo nerc-ocp-apps --network-hosts-summary data/network-hosts-summary.json --drawio-out ocp-topology-<timestamp>.drawio`
    - Verify draw.io output:
      - [ ] Cluster headers show nodes after cluster name (e.g., `nerc-ocp-prod | ctl[0-2], wrk[0-89]`)
      - [ ] Internal Route boxes are diamond-shaped with VLAN + subnet, no "Internal Route" label
      - [ ] Firewall connection lines staggered, no overlaps, each diamond connects at unique point
      - [ ] Infrastructure swimlanes render correctly
      - [ ] operator-network-report.json generated in out/

14. **Manual draw.io validation**
    - Open in draw.io editor: check swimlane alignment, box positioning, line routing
    - Verify edge labels & dimensions match design
    - Test swimlane editing (should not corrupt per drawio-swimlane skill)

15. **Create test cases**
    - Unit tests for network-hosts-summary.json parsing
    - Integration test: CLI runs without errors, all outputs present
    - Visual regression: compare ocp-topology-<timestamp>.drawio against baseline

## Relevant Files
- `src/ocp_topology_tool/drawio.py` — main generation code (~1600 lines), key sections: cluster header rendering, ingress chain (~1000-1059), firewall edges (~1544-1567)
- `data/network-hosts-summary.json` — NEW, canonical VLAN inventory
- `src/ocp_topology_tool/cli.py` — argument parsing & output orchestration
- `src/ocp_topology_tool/models.py` — TopologySummary dataclass (may need extension)
- `src/ocp_topology_tool/network_report.py` — rename network-report.json generation

## Verification Checklist
1. [ ] ocp-topology CLI runs without errors
2. [ ] network-hosts-summary.json validates as valid JSON
3. [ ] operator-network-report.json generated in out/
4. [ ] draw.io file loads without corruption
5. [ ] Cluster headers show nodes after name (e.g., "nerc-ocp-prod | ctl[0-2], wrk[0-89]")
6. [ ] Internal Route boxes are diamond-shaped, showing "vlan 2172" and "10.30.6.0/23", no "Internal Route" label
7. [ ] Firewall connection lines staggered vertically, no overlaps, each diamond connects at unique point on firewall bottom
8. [ ] Infrastructure swimlanes render and connect correctly
9. [ ] Timestamp-based versioning applied (YYYYMMDD-HHMM format for draw.io file)

## Decisions & Scope
- **Included**: VLAN/subnet mapping, node abbreviations in cluster headers, firewall line routing (staggered entries), infrastructure swimlanes, Internal Route diamond shape with VLAN + subnet
- **Excluded**: OBM network rendering, rack-level topology, MAC address propagation to draw.io
- **Future**: Could extend infrastructure swimlanes to show IPMI/BMC connections, storage replication paths

## Constraints & Risks
- draw.io repositioning firewall lines may require tuning entry point spacing (y-offset per route index)
- Infrastructure swimlanes at similar level as clusters may reduce space for cluster content — may need horizontal scrolling
- network-hosts-summary.json must be manually updated when ansible-dhcp-vars.yml changes (no auto-sync mechanism yet)
