"""Generate only the dedicated Kubernetes worker, never credentials or monitoring routes."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloudops.alerts.transport import KEYWORD, SERVICES, Clients

APP = "cloudops-alerts"


def resources(config, image, namespace, secret, storage, *, live=False, consult=False):
    allowed = {
        "endpoints",
        "prometheus_names",
        "mesh_source",
        "dependency_aliases",
        "production_resources",
        "model",
        "keyword",
        "signed",
        "interval",
        "escalate_after",
        "notify",
    }
    if set(config) - allowed or set(config["endpoints"]) - SERVICES:
        raise ValueError("unsupported settings")
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", v) for v in (namespace, secret, storage)):
        raise ValueError("invalid name")
    if not re.fullmatch(r"[A-Za-z0-9./_-]+(?::[0-9a-f]{12,64}|@sha256:[0-9a-f]{64})", image):
        raise ValueError("use a preloaded content-tagged or digest-pinned image")
    clients = Clients(config, None)
    if not KEYWORD.fullmatch(clients.keyword) or not all(
        re.fullmatch(r"[a-f0-9]{24}", k) for k in clients.approved
    ):
        raise ValueError("invalid delivery or inventory configuration")
    if not all(
        k in ("metrics", "probes") and re.fullmatch(r"[\w./-]{1,140}", v)
        for k, v in clients.prometheus_names.items()
    ):
        raise ValueError("invalid Prometheus name")
    if live and (config.get("notify") is not True or consult):
        raise ValueError("live requires explicit opt-in and no preflight flags")
    data = json.dumps({**config, "notify": live}, ensure_ascii=False, sort_keys=True)
    revision = hashlib.sha256((image + data + secret + str(consult)).encode()).hexdigest()[:12]
    name = APP if live else APP + "-check-" + revision
    cm_name = APP + "-" + revision
    labels = {"app.kubernetes.io/name": APP, "app.kubernetes.io/instance": name}

    def resource(api, kind, resource_name, **options):
        return {
            "apiVersion": api,
            "kind": kind,
            "metadata": {"name": resource_name, "namespace": namespace, "labels": labels},
            **options,
        }

    bundle = [resource("v1", "ConfigMap", cm_name, immutable=True, data={"config.json": data})]
    keys = ["DINGTALK_WEBHOOK_URL"]
    if clients.signed:
        keys.append("DINGTALK_WEBHOOK_SECRET")
    keys.extend(
        key
        for name_, key in (
            ("keep", "KEEP_API_KEY"),
            ("bridge", "BRIDGE_TOKEN"),
            ("holmes", "HOLMES_API_KEY"),
        )
        if name_ in clients.urls
    )
    volumes = [
        {"name": "config", "configMap": {"name": cm_name}},
        {
            "name": "keys",
            "secret": {
                "secretName": secret,
                "defaultMode": 0o440,
                "items": [{"key": k, "path": k} for k in keys],
            },
        },
    ]
    mounts = [
        {"name": "config", "mountPath": "/etc/cloudops", "readOnly": True},
        {"name": "keys", "mountPath": "/etc/cloudops-keys", "readOnly": True},
    ]
    container = {
        "name": "monitor",
        "image": image,
        "imagePullPolicy": "Never",
        "args": ["run"] if live else ["check"] + (["--consult"] if consult else []),
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "20m", "memory": "48Mi"},
            "limits": {"cpu": "250m", "memory": "192Mi"},
        },
        "volumeMounts": mounts,
    }
    template = {
        "metadata": {"labels": labels, "annotations": {"sidecar.istio.io/inject": "false"}},
        "spec": {
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 10001,
                "runAsGroup": 10001,
                "fsGroup": 10001,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "terminationGracePeriodSeconds": 90,
            "containers": [container],
            "volumes": volumes,
        },
    }
    if live:
        bundle.append(
            resource(
                "v1",
                "PersistentVolumeClaim",
                APP + "-state",
                spec={
                    "storageClassName": storage,
                    "accessModes": ["ReadWriteOnce"],
                    "resources": {"requests": {"storage": "256Mi"}},
                },
            )
        )
        volumes.append({"name": "state", "persistentVolumeClaim": {"claimName": APP + "-state"}})
        mounts.append({"name": "state", "mountPath": "/state"})
        for command, probe in (("ready", "readinessProbe"), ("alive", "livenessProbe")):
            container[probe] = {
                "exec": {"command": ["python", "-m", "cloudops.alerts", command]},
                "initialDelaySeconds": 12 if command == "ready" else 120,
                "timeoutSeconds": 5,
                "periodSeconds": 30,
                "failureThreshold": 4,
            }
        bundle.append(
            resource(
                "apps/v1",
                "Deployment",
                name,
                spec={
                    "replicas": 1,
                    "revisionHistoryLimit": 3,
                    "strategy": {"type": "Recreate"},
                    "selector": {"matchLabels": labels},
                    "template": template,
                },
            )
        )
    else:
        template["spec"]["restartPolicy"] = "Never"
        bundle.append(
            resource(
                "batch/v1",
                "Job",
                name,
                spec={
                    "backoffLimit": 0,
                    "activeDeadlineSeconds": 180,
                    "ttlSecondsAfterFinished": 1800,
                    "template": template,
                },
            )
        )
    return {"apiVersion": "v1", "kind": "List", "items": bundle}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for option in ("config", "image", "namespace", "secret", "storage"):
        p.add_argument("--" + option, required=True)
    p.add_argument("--live", action="store_true")
    p.add_argument("--consult", action="store_true")
    args = p.parse_args()
    try:
        cfg = json.loads(Path(args.config).read_text(encoding="utf8"))
        print(
            json.dumps(
                resources(
                    cfg,
                    args.image,
                    args.namespace,
                    args.secret,
                    args.storage,
                    live=args.live,
                    consult=args.consult,
                )
            )
        )
    except Exception:
        sys.exit("Invalid settings. Keep all credentials in the separate Secret volume.")
