"""Write access is opt-in. The bridge owns its final approval and execution."""

import httpx

from cloudops.providers.common import env, probe
from cloudops.workflows.approval import Precondition


def execute(cfg, a, plan):
    if cfg.get("live_actions") is not True:
        raise Precondition()
    account = cfg["accounts"][a["account"]]
    if plan["env"] != account["env"]:
        raise Precondition()
    if plan["route"] == "bridge":
        bridge = cfg["bridge"]
        url = bridge["url"].rstrip("/")
        if not url.startswith("https://"):
            raise Precondition()
        r = httpx.get(
            url + "/v1/approvals",
            headers={"X-Bridge-Token": env(bridge["token"])},
            params={"status": "pending"},
            timeout=10,
        )
        r.raise_for_status()
        keys = ("incident_id", "runbook_id", "resource", "namespace", "service")
        matches = [
            x
            for x in r.json()["items"]
            if x["status"] == "pending" and all(x[k] == plan["target"][k] for k in keys)
        ]
        if len(matches) != 1:
            if not matches and bridge.get("enqueue_verified") is True and not r.json()["items"]:
                # Opt-in only for a bridge configured to enforce its own final approval.
                response = httpx.post(
                    url + "/v1/diagnosis",
                    headers={"X-Bridge-Token": env(bridge["token"])},
                    json={
                        "incident_id": plan["target"]["incident_id"],
                        "source": "cloudops-" + a["id"],
                        "force": False,
                    },
                    timeout=10,
                )
                response.raise_for_status()
                job = response.json()
                if job["incident_id"] == plan["target"]["incident_id"] and job["status"] in (
                    "queued",
                    "duplicate",
                ):
                    return "bridge/task/" + job["task_id"]
                return None
            raise Precondition()
        return "bridge/pending/" + matches[0]["id"]
    if plan["route"] != "qiniu_refresh" or account["provider"] != "qiniu":
        raise Precondition()
    from urllib.parse import urlsplit

    from cloudops.providers.qiniu_cloud import cdn

    target = plan["target"]
    url = urlsplit(target["url"])
    if (
        url.scheme != "https"
        or url.netloc not in account["domains"]
        or not url.path.strip("/")
        or url.query
        or url.fragment
    ):
        raise Precondition()
    if not target["origin"].startswith("https://"):
        raise Precondition()
    origin = probe(target["origin"])
    if origin["status"] != 200 or not origin["bytes"]:
        raise Precondition()
    body, response = cdn(account, write=True).refresh_urls([target["url"]])
    if response.status_code != 200 or body.get("code", 200) != 200:
        return None
    return body.get("requestId") or body.get("request_id")
