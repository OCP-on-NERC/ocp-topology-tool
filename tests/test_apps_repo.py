from pathlib import Path

from ocp_topology_tool.apps_repo import normalize_app_name, parse_kustomization_resources


def test_parse_kustomization_resources(tmp_path: Path) -> None:
    kustomization = tmp_path / "kustomization.yaml"
    kustomization.write_text(
        """apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ../lib/cluster-scope
  - logging
  - openshift-gitops/
nameSuffix: -infra
"""
    )

    assert parse_kustomization_resources(kustomization) == [
        "../lib/cluster-scope",
        "logging",
        "openshift-gitops/",
    ]


def test_normalize_app_name_prefers_source_path_component() -> None:
    assert normalize_app_name("nerc-ocp-infra-acm", "acm/overlays/nerc-ocp-infra") == "acm"
    assert normalize_app_name("vault-config", "vault/config/overlays/nerc-ocp-infra") == "vault-config"
