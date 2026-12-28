"""Offline invariants of the dedicated console deployment."""

import json
import sys
from pathlib import Path

import pytest

from deploy.console_manifest import main, render

EXAMPLE = Path("deploy/console.example.json")
CFG = json.loads(EXAMPLE.read_text())


def test_isolated_workload_and_key_boundaries():
    cfg = json.loads(Path("deploy/console.server.json").read_text())
    for name in (
        "monitor",
        "live_actions",
        "dingtalk",
        "console_stream",
        "stream_replies",
        "publish_pr",
    ):
        assert cfg[name] is False
    assert not cfg["users"] and cfg["accounts"] == {"local-pc": {"env": "local", "sources": {}}}
    resources, site = render(CFG)
    items = resources["items"]
    assert [o["kind"] for o in items] == [
        "NetworkPolicy",
        "PersistentVolumeClaim",
        "PersistentVolumeClaim",
        "Deployment",
        "Service",
    ]
    assert all(o["metadata"]["namespace"] == CFG["namespace"] for o in items)
    policy, _, _, deployment, service = [o["spec"] for o in items]
    assert deployment["replicas"] == 1 and deployment["strategy"]["type"] == "Recreate"
    assert (
        deployment["selector"]["matchLabels"]
        == service["selector"]
        == policy["podSelector"]["matchLabels"]
    )
    pod = deployment["template"]["spec"]
    assert not pod["automountServiceAccountToken"] and pod["securityContext"]["runAsNonRoot"]
    collector, web = pod["containers"]
    for c in (web, collector):
        assert c["image"] == CFG["image"] and c["imagePullPolicy"] == "Never"
        assert c["securityContext"]["readOnlyRootFilesystem"]
        assert c["securityContext"]["capabilities"]["drop"] == ["ALL"]
        assert "--no-proxy-headers" in c["command"]
        mounts = {m["name"]: m for m in c["volumeMounts"]}
        assert mounts["bridge"]["readOnly"] == (c is web)
        n = c["name"]
        assert set(mounts) == {n, n + "-key", n + "-tmp", "bridge"} | (
            {"tls"} if c is web else set()
        )
        assert mounts[n + "-key"]["readOnly"]
    assert "ports" not in collector and "--uds" in collector["command"]
    assert "pc.accounts:app" in collector["command"] and "pc.web:app" in web["command"]
    assert web["command"][web["command"].index("--ssl-cert-reqs") + 1] == "2"
    assert web["env"][-1] == {"name": "CLOUDOPS_CONSOLE_HOST", "value": CFG["host"]}
    assert policy["ingress"][0]["from"] == [{"ipBlock": {"cidr": CFG["gateway"] + "/32"}}]
    assert policy["egress"][0]["to"] == [{"ipBlock": {"cidr": CFG["dns"] + "/32"}}]
    assert policy["egress"][1]["ports"] == [{"protocol": "TCP", "port": 443}]
    assert service["externalTrafficPolicy"] == "Local"
    assert service["ports"][0]["nodePort"] == CFG["node_port"]
    assert site.count(f"proxy_pass https://{CFG['node']}:{CFG['node_port']};") == 2
    assert f"proxy_ssl_name {CFG['host']};" in site and "proxy_ssl_verify on;" in site
    assert "proxy_ssl_certificate_key" in site and "Strict-Transport-Security" in site
    assert "@" not in site and "cloudops.alerts" not in json.dumps(resources)


@pytest.mark.parametrize(
    "change",
    [
        {"host": "*.example.invalid"},
        {"host": "console.test;\ninclude secret"},
        {"host": "127.0.0.1"},
        {"node": "192.0.2.30:443"},
        {"gateway": "0.0.0.0/0"},
        {"node_port": True},
        {"node_port": 65536},
        {"dns": "127.0.0.1"},
        {"image": "bad:latest"},
        {"image": "bad"},
        {"namespace": "default"},
        {"namespace": "kube-system"},
        {"storage_class": "../../bad"},
        {"password": "forbidden"},
    ],
)
def test_no_unsafe_configuration(change):
    with pytest.raises(ValueError):
        render(CFG | change)


def test_cli_is_offline_and_does_not_replace_a_previous_render(tmp_path, monkeypatch):
    out = tmp_path / "review"
    monkeypatch.setattr(sys, "argv", ["render", "--config", str(EXAMPLE), "--out", str(out)])
    main()
    assert json.loads((out / "resources.json").read_text()) == render(CFG)[0]
    assert (out / "console.conf").read_text() == render(CFG)[1]
    with pytest.raises(FileExistsError):
        main()
