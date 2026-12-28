"""Render the HTTPS console and its edge proxy offline. No API calls or secrets."""

import argparse
import json
import re
from ipaddress import IPv4Address
from pathlib import Path

EXCLUDED = [
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "224.0.0.0/4",
    "240.0.0.0/4",
]
COLLECTOR = "/app/bridge/collector.sock"


def validate(cfg):
    fields = {"namespace", "image", "host", "node", "gateway", "dns", "node_port", "storage_class"}
    if not isinstance(cfg, dict) or set(cfg) != fields:
        raise ValueError("expected only the fields in console.example.json")
    if any(not isinstance(cfg[k], str) for k in fields - {"node_port"}):
        raise ValueError("expected string fields")
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    for k in ("namespace", "storage_class"):
        if not re.fullmatch(label, cfg[k]):
            raise ValueError(k)
    if cfg["namespace"] == "default" or cfg["namespace"].startswith("kube-"):
        raise ValueError("choose a dedicated namespace")
    if len(cfg["host"]) > 253 or not re.fullmatch(rf"(?:{label}\.)+[a-z]{{2,63}}", cfg["host"]):
        raise ValueError("host")
    for k in ("node", "gateway", "dns"):
        ip = IPv4Address(cfg[k])
        if ip.is_unspecified or ip.is_multicast or ip.is_reserved or ip.is_loopback:
            raise ValueError(k)
    if type(cfg["node_port"]) is not int or not 30000 <= cfg["node_port"] <= 32767:
        raise ValueError("node_port")
    if not re.fullmatch(
        r"(?:[a-z0-9.-]+:[0-9]+/)?[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}|@sha256:[0-9a-f]{64})",
        cfg["image"],
    ) or cfg["image"].endswith(":latest"):
        raise ValueError("specify a versioned image or digest")


def container(name, cfg):
    web = name == "web"
    mounts = [
        {"name": name, "mountPath": "/app/runtime"},
        {"name": "bridge", "mountPath": "/app/bridge", "readOnly": web},
        {"name": name + "-tmp", "mountPath": "/tmp"},
        {
            "name": name + "-key",
            "mountPath": "/etc/cloudops/master",
            "subPath": "master",
            "readOnly": True,
        },
    ]
    env = [{"name": "CLOUDOPS_KEY_FILE", "value": "/etc/cloudops/master"}]
    cmd = [
        "python",
        "-m",
        "uvicorn",
        "pc.web:app" if web else "pc.accounts:app",
        "--no-proxy-headers",
        "--no-access-log",
        "--log-level",
        "warning",
        "--no-server-header",
    ]
    if web:
        cmd += [
            "--host",
            "0.0.0.0",
            "--port",
            "8443",
            "--ssl-certfile",
            "/cert/server.crt",
            "--ssl-keyfile",
            "/cert/server.key",
            "--ssl-ca-certs",
            "/cert/ca.crt",
            "--ssl-cert-reqs",
            "2",
        ]
        mounts.append({"name": "tls", "mountPath": "/cert", "readOnly": True})
        env.append({"name": "CLOUDOPS_CONSOLE_HOST", "value": cfg["host"]})
        probe = {"tcpSocket": {"port": 8443}}
    else:
        cmd += ["--uds", COLLECTOR]
        check = (
            "import httpx; "
            f"r=httpx.Client(transport=httpx.HTTPTransport(uds='{COLLECTOR}'),trust_env=False)"
            ".get('http://collector/console/accounts',headers={'X-CloudOps':'local'});"
            "r.raise_for_status()"
        )
        probe = {"exec": {"command": ["python", "-c", check]}}
    return {
        "name": name,
        "image": cfg["image"],
        "imagePullPolicy": "Never",
        "command": cmd,
        "env": env,
        "volumeMounts": mounts,
        **({"ports": [{"name": "https", "containerPort": 8443}]} if web else {}),
        "readinessProbe": {
            **probe,
            "initialDelaySeconds": 6,
            "periodSeconds": 20,
            "timeoutSeconds": 6,
            "failureThreshold": 3,
        },
        "livenessProbe": {
            **probe,
            "initialDelaySeconds": 75,
            "periodSeconds": 60,
            "timeoutSeconds": 10,
            "failureThreshold": 5,
        },
        "resources": {
            "requests": {"cpu": "50m", "memory": "128Mi"},
            "limits": {"cpu": "1000m", "memory": "768Mi"},
        },
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
    }


def network(cfg):
    def address(key):
        return {"ipBlock": {"cidr": cfg[key] + "/32"}}

    return {
        "podSelector": {"matchLabels": {"app": cfg["namespace"]}},
        "policyTypes": ["Ingress", "Egress"],
        "ingress": [{"from": [address("gateway")], "ports": [{"protocol": "TCP", "port": 8443}]}],
        "egress": [
            {
                "to": [address("dns")],
                "ports": [{"protocol": p, "port": 53} for p in ("TCP", "UDP")],
            },
            {
                "to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": EXCLUDED}}],
                "ports": [{"protocol": "TCP", "port": 443}],
            },
        ],
    }


def render(cfg):
    validate(cfg)
    items = []

    def item(kind, name, spec, api="v1"):
        items.append(
            {
                "apiVersion": api,
                "kind": kind,
                "metadata": {
                    "name": name,
                    "namespace": cfg["namespace"],
                    "labels": {"app": cfg["namespace"]},
                },
                "spec": spec,
            }
        )

    item("NetworkPolicy", "only-gateway", network(cfg), "networking.k8s.io/v1")
    volumes = [
        {"name": "bridge", "emptyDir": {"medium": "Memory", "sizeLimit": "2Mi"}},
        {"name": "tls", "secret": {"secretName": "origin-tls", "defaultMode": 0o440}},
    ]
    for name, size in (("web", "1Gi"), ("collector", "4Gi")):
        item(
            "PersistentVolumeClaim",
            name,
            {
                "storageClassName": cfg["storage_class"],
                "accessModes": ["ReadWriteOnce"],
                "resources": {"requests": {"storage": size}},
            },
        )
        volumes.extend(
            [
                {"name": name, "persistentVolumeClaim": {"claimName": name}},
                {
                    "name": name + "-key",
                    "secret": {"secretName": name + "-key", "defaultMode": 0o440},
                },
                {"name": name + "-tmp", "emptyDir": {"sizeLimit": "128Mi"}},
            ]
        )
    pod = {
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "terminationGracePeriodSeconds": 45,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 10001,
            "runAsGroup": 10001,
            "fsGroup": 10001,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [container(name, cfg) for name in ("collector", "web")],
        "volumes": volumes,
    }
    item(
        "Deployment",
        "console",
        {
            "replicas": 1,
            "strategy": {"type": "Recreate"},
            "revisionHistoryLimit": 3,
            "selector": {"matchLabels": {"app": cfg["namespace"]}},
            "template": {
                "metadata": {
                    "labels": {"app": cfg["namespace"]},
                    "annotations": {"sidecar.istio.io/inject": "false"},
                },
                "spec": pod,
            },
        },
        "apps/v1",
    )
    item(
        "Service",
        "console",
        {
            "type": "NodePort",
            "externalTrafficPolicy": "Local",
            "selector": {"app": cfg["namespace"]},
            "ports": [
                {"name": "https", "port": 443, "targetPort": 8443, "nodePort": cfg["node_port"]}
            ],
        },
    )
    template = Path(__file__).with_name("console.nginx.conf.template").read_text(encoding="utf8")
    proxy = template.replace("@HOST@", cfg["host"]).replace(
        "@UPSTREAM@", f"{cfg['node']}:{cfg['node_port']}"
    )
    return {"apiVersion": "v1", "kind": "List", "items": items}, proxy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="new private directory")
    args = parser.parse_args()
    manifest, site = render(json.loads(args.config.read_text(encoding="utf-8-sig")))
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    (args.out / "resources.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")
    (args.out / "console.conf").write_text(site, encoding="utf8")


if __name__ == "__main__":
    main()
