# ocp_topology_tool — cross-repository OpenShift topology analysis.
#
# This package reads one or more GitOps-managed OpenShift configuration
# and application repositories, synthesises a topology summary, and
# produces draw.io architecture diagrams and optional security/network reports.
#
# Primary entry points:
#   ocp-topology           (installed CLI script, defined in pyproject.toml)
#   python -m ocp_topology_tool  (equivalent module invocation)
#   build_topology_summary()     (topology.py — programmatic API)
"""Standalone topology analysis package for OCP GitOps repositories."""
