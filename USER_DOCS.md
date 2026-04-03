# OCP Topology Tool — User Guide

This guide walks a first-time user through everything needed to run the tool against a fresh set of repositories and produce a topology summary and draw.io diagram.

---

## Table of Contents

1. [Required Repositories](#required-repositories)
2. [Optional Repositories](#optional-repositories)
3. [Environment Setup](#environment-setup)
4. [Recommended Directory Layout](#recommended-directory-layout)
5. [Supporting Input Files](#supporting-input-files)
   - [external-services.json](#external-servicesjson)
   - [user-access-profiles.json](#user-access-profilesjson)
   - [oc_csv.out — Operator Version Injection](#oc_csvout--operator-version-injection)
6. [Running the Tool](#running-the-tool)
   - [Minimum Working Command](#minimum-working-command)
   - [Full-Featured Command](#full-featured-command)
7. [CLI Reference](#cli-reference)
8. [Understanding the Outputs](#understanding-the-outputs)

---

## Required Repositories

The tool requires at least two GitOps repositories cloned locally.

### Config repo (`--config-repo`)

A repository that manages OpenShift cluster-scope configuration declaratively. The tool expects:

- `cluster-scope/overlays/<cluster-name>/kustomization.yaml` — per-cluster operator bundle lists
- `cluster-scope/base/` — base operator subscriptions and namespace definitions
- `cluster-scope/bundles/` — named groups of related operators
- Operator `Subscription` YAML files containing `spec.channel`, `spec.startingCSV`, and `spec.source`
- `ClusterRoleBinding` / `RoleBinding` YAML files that define RBAC groups

**Example:** `nerc-ocp-config` (the NERC organisation's OpenShift configuration repository)

### Apps repo (`--apps-repo`)

A repository that manages application deployments declaratively via Argo CD. The tool expects:

- `clusters/<cluster-name>/kustomization.yaml` — top-level resource list for each cluster
- Argo CD `Application` manifests (YAML files with `kind: Application`) under the per-cluster directories
- A `clusters/lib/` directory containing shared kustomization overlays referenced from multiple clusters

**Example:** `nerc-ocp-apps` (the NERC organisation's application deployment repository)

---

## Optional Repositories

These repositories extend coverage to clusters or workloads not managed through the primary apps repo.

### k8s-operators repo (`--k8s-operators-repo`)

A repository that manages additional Kubernetes operator deployments for non-standard clusters (e.g. "shift" clusters). The tool expects:

- `k8s/overlays/<cluster-name>/kustomization.yaml` — per-cluster resource list
- `k8s/base/<resource-name>/kustomization.yaml` — base kustomization for each operator resource

When supplied, clusters discovered in this repo are added to the topology summary alongside their namespace mappings inferred from kustomize files.

**Example:** `nerc-k8s-operators`

### mss-keycloak repo (`--mss-keycloak-repo`)

A repository managing a Keycloak instance and its OAuth client configurations. The tool expects:

- `k8s/overlays/<cluster-name>/kustomization.yaml` — cluster-specific overlay
- `k8s/base/kustomization.yaml` — base resources (the Keycloak core deployment)
- `k8s/overlays/<cluster-name>/clients/*.yaml` — per-client configuration files

When supplied, Keycloak and its clients are added to the `nerc-shift-1` cluster in the topology (hardcoded; adjust if your deployment differs).

**Example:** `mss-keycloak`

---

## Environment Setup

```bash
# 1. Clone the tool
git clone https://github.com/<your-org>/ocp-topology-tool.git
cd ocp-topology-tool

# 2. Create a virtual environment (Python 3.11+ required)
python3 -m venv .venv
source .venv/bin/activate

# 3. Install the tool in editable mode
pip install -e .

# 4. Clone your GitOps repositories alongside the tool (recommended layout below)
```

Alternatively, skip step 3 and use `PYTHONPATH=src python3 -m ocp_topology_tool` for all commands shown in this guide. All examples below use the installed `ocp-topology` command.

---

## Recommended Directory Layout

The tool accepts any absolute path for each repository. A convenient convention is to keep everything in one parent directory:

```
~/GitHub/
├── ocp-topology-tool/          # This tool
├── nerc-ocp-config/            # Config repo (--config-repo)
├── nerc-ocp-apps/              # Apps repo (--apps-repo)
├── nerc-k8s-operators/         # Optional k8s-operators repo (--k8s-operators-repo)
└── mss-keycloak/               # Optional Keycloak repo (--mss-keycloak-repo)
```

Nothing in the tool requires this exact layout — the paths given to each `--*-repo` flag are fully independent.

---

## Supporting Input Files

### `external-services.json`

Defines external provider swimlanes that appear above the data-centre boundary in the draw.io diagram, and the directed data-flow arrows that connect them to clusters or components.

**Schema:**

```json
{
  "services": [
    {
      "id": "aws",
      "name": "AWS",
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
      "target_ref": "gateway:nerc-ocp-infra",
      "target_cluster": "nerc-ocp-infra"
    }
  ]
}
```

**`source_ref` / `target_ref` formats:**

| Pattern | Description |
|---|---|
| `service:<id>:item:<item name>` | An item inside an external service swimlane |
| `gateway:<cluster-name>` | The Internal Route box for a cluster |
| `cluster:<cluster-name>:component:<component-name>` | A named component inside a cluster (baseline or cluster-scope) |
| `component:<component-name>` | A globally resolved component name |

The `x` and `y` fields on services are ignored — positions are calculated automatically by the layout engine. Only colour and size fields affect the rendered output.

Pass this file to the tool with `--external-services-in data/external-services.json`.

---

### `user-access-profiles.json`

Maps named user roles and access types to the clusters they access. The diagram renders user annotation boxes above the data-centre boundary; privileged users appear to the left of external services, non-privileged users to the right.

**Schema:**

```json
{
  "users": [
    {
      "role": "SysAdmin",
      "type": "privileged",
      "clusters": ["nerc-ocp-infra", "nerc-ocp-obs"]
    },
    {
      "role": "Student",
      "type": "non-privileged",
      "clusters": ["nerc-ocp-edu"]
    }
  ]
}
```

- `role` — displayed as a label in the diagram
- `type` — any string containing both `"non"` and `"priv"` (case-insensitive) is treated as non-privileged; everything else is privileged
- `clusters` — list of cluster names this role accesses; used to draw connecting arrows

Pass this file to the tool with `--user-access-profiles-in data/user-access-profiles.json`.

---

### `oc_csv.out` — Operator Version Injection

When you want live operator version strings annotated in the diagram and the version mapping report, capture a CSV listing from a running cluster and pass it to `--csv-versions`.

```bash
# Capture from a live cluster
oc get csv -A > data/oc_csv.out

# Pass to the tool
ocp-topology ... --csv-versions data/oc_csv.out
```

The tool parses the package name and version from each row using a normalized fuzzy-match strategy that handles operator aliases and naming variations. The version mapping report (`--version-report-out`) shows which names matched, which strategy resolved them, and which names were left unmatched.

This file is entirely optional. If omitted, diagram nodes show `v?.?.?` placeholders where versions would appear.

---

## Running the Tool

### Minimum Working Command

This produces only a topology summary JSON from the two required repositories. No diagram or additional reports are generated.

```bash
ocp-topology \
  --config-repo ~/GitHub/nerc-ocp-config \
  --apps-repo   ~/GitHub/nerc-ocp-apps \
  --out         out/topology-summary.json
```

Open `out/topology-summary.json` to inspect the full topology: shared baseline, per-cluster applications, cluster-scope operators, RBAC groups, and component families.

---

### Full-Featured Command

This layers in all optional inputs and produces every available output:

```bash
ocp-topology \
  --config-repo          ~/GitHub/nerc-ocp-config \
  --apps-repo            ~/GitHub/nerc-ocp-apps \
  --k8s-operators-repo   ~/GitHub/nerc-k8s-operators \
  --mss-keycloak-repo    ~/GitHub/mss-keycloak \
  --exclude-cluster      hypershift1 \
  --min-cluster-operators 5 \
  --csv-versions         data/oc_csv.out \
  --external-services-in data/external-services.json \
  --user-access-profiles-in data/user-access-profiles.json \
  --out                  out/topology-summary.json \
  --drawio-out           out/topology.drawio \
  --version-report-out   out/version-mapping-report.json \
  --encryption-report-out out/encryption-report.json \
  --network-report-out   out/network-report.json
```

The tool will interactively prompt (on a TTY) whether to skip any clusters whose swimlane count falls below `--min-cluster-operators`. Pass `--keep-small-clusters` to suppress that prompt and include all clusters unconditionally, or pass `--min-cluster-operators 0` to disable the check entirely for unattended runs.

---

## CLI Reference

All flags are available via `ocp-topology --help`.

### Required

| Flag | Type | Description |
|---|---|---|
| `--config-repo` | path | Path to the config GitOps repository (required) |
| `--apps-repo` | path | Path to the apps GitOps repository (required) |

### Optional Repositories

| Flag | Type | Description |
|---|---|---|
| `--k8s-operators-repo` | path | Path to an additional k8s-operators repository for shift-cluster coverage |
| `--mss-keycloak-repo` | path | Path to an mss-keycloak repository for Keycloak/client application coverage |

### Cluster Filtering

| Flag | Type | Default | Description |
|---|---|---|---|
| `--exclude-cluster` | string (repeatable) | — | Always exclude a cluster by name; may be specified multiple times |
| `--min-cluster-operators` | int | `5` | On a TTY, prompt to skip clusters whose swimlane count is below this threshold; in non-interactive mode, skip automatically. Set to `0` to disable |
| `--keep-small-clusters` | flag | off | Suppress the small-cluster filter entirely; include all clusters regardless of swimlane count |

### Output Paths

| Flag | Type | Default | Description |
|---|---|---|---|
| `--out` | path | `out/topology-summary.json` | Path for the topology summary JSON |
| `--drawio-out` | path | — | Path for the draw.io XML output; if omitted, no diagram is generated |
| `--version-report-out` | path | — | Path for the full version mapping report JSON |
| `--unmatched-versions-out` | path | — | Path for a plain-text file listing operator names that could not be version-matched |
| `--encryption-report-out` | path | — | Path for the encryption evidence report JSON |
| `--network-report-out` | path | — | Path for the network exposure/isolation report JSON |

> **Auto-increment:** If an output path already exists (e.g. because draw.io has the file open), the tool writes to `<stem>-1.<ext>`, then `<stem>-2.<ext>`, etc., printing a notice to stdout. This prevents silent overwrites.

### Input Data Files

| Flag | Type | Description |
|---|---|---|
| `--csv-versions` | path | Path to `oc get csv -A` output for live operator version injection |
| `--external-services-in` | path | JSON file defining external service swimlanes and data-flow connections for the diagram |
| `--user-access-profiles-in` | path | JSON file mapping user roles/types to clusters for the diagram |

---

## Understanding the Outputs

### `topology-summary.json`

The central output. Contains:

- `shared_baseline_apps` — application names present in every OCP cluster (the intersection)
- `shared_baseline_components` — operator bundle names present in every cluster's cluster-scope overlay
- `clusters` — array of per-cluster objects: `cluster_specific_apps`, `cluster_scope_components`, `app_families`, `cluster_scope_component_families`, `rbac_groups`, and `source_paths`
- `config_overlay_map` — which clusters each config-repo component is deployed to
- `component_namespaces` — inferred Kubernetes namespace for each component

### `topology.drawio`

An XML file readable by the draw.io desktop application or [app.diagrams.net](https://app.diagrams.net/). The diagram includes:

- A **Shared Baseline** swimlane showing operators and apps common to all clusters
- Per-cluster swimlanes with colour-coded family indicators (Red Hat, community, custom)
- **Namespace** sub-swimlanes grouping operators by install namespace
- **Internal Route** boxes at cluster boundaries with dashed lines to the firewall
- External service swimlanes (AWS, GitHub, etc.) above the MGHPCC data-centre boundary
- User annotation boxes (privileged and non-privileged) connected by dashed arrows
- A legend explaining colour coding, version source badges, and security indicators

### `encryption-report.json`

A per-component report of encryption evidence found in the config repo. Mechanisms detected: `route-tls` (OpenShift Route with TLS), `service-ca` (Service CA certificate annotations), `service-mesh` (Istio/Service Mesh resources), `cert-manager` (cert-manager Certificate/Issuer resources).

### `network-report.json`

A per-component report classifying each component by:
- **Exposure**: `external-route` (an OpenShift Route was found) or `internal-only`
- **Isolation**: `network-policy-evidence` (a NetworkPolicy was found) or `no-network-policy-evidence`

### `version-mapping-report.json`

Shows for each operator name which version string was resolved, via which strategy (`csv`, `csv-alias`, `sub-startingcsv`, `sub-channel`, etc.), and lists all names that could not be matched. Useful for tuning `VERSION_ALIASES` in `drawio.py` when adding new operators.
