import datetime as dt
import json
import math
from pathlib import Path

from cloudops.agents.engine import CST
from cloudops.providers.common import get_json, probe


def load(account, info, spec, now):
    kind = spec["type"]
    today = dt.datetime.fromtimestamp(now, CST).date()
    if kind == "http":
        return {"checks": [{"resource": spec["resource"], **probe(spec["url"])}]}
    if kind == "feed":
        payload = (
            json.loads(Path(spec["file"]).read_text(encoding="utf-8"))
            if "file" in spec
            else get_json(spec["url"], spec.get("token"))
        )
        if payload["account"] != account or payload["env"] != info["env"]:
            raise ValueError("scope mismatch")
        if not 0 <= now - payload["at"] <= spec.get("max_age", 600):
            raise ValueError("stale")
        return payload["data"]
    if kind == "prometheus":
        url = spec["url"].rstrip("/") + "/api/v1/"
        params = {"query": spec["query"]}
        if spec.get("history"):
            params.update(start=now - 14 * 86400, end=now, step=300)
        body = get_json(
            url + ("query_range" if spec.get("history") else "query"), spec.get("token"), params
        )
        if body["status"] != "success" or len(body["data"]["result"]) != 1:
            raise ValueError("ambiguous series")
        series = body["data"]["result"][0]
        if spec.get("history"):
            vals = series["values"]
            if not 0 <= now - vals[-1][0] <= 600 or any(
                b[0] - a[0] != 300 for a, b in zip(vals, vals[1:], strict=False)
            ):
                raise ValueError("incomplete history")
            return {
                "usage": [
                    {
                        "resource": spec["resource"],
                        "percent": [float(x[1]) for x in vals],
                        "interval": 300,
                        "n_minus_one_safe": spec.get("n_minus_one_safe", False),
                        "requests_checked": spec.get("requests_checked", False),
                    }
                ]
            }
        at, value = series["value"]
        if not 0 <= now - at <= 600 or not math.isfinite(float(value)):
            raise ValueError("invalid sample")
        return {
            "signals": [
                {
                    "resource": spec["resource"],
                    "rule": spec["rule"],
                    "bad": float(value) >= spec["threshold"],
                }
            ]
        }
    if kind == "keep":
        import httpx

        from cloudops.providers.common import env

        if not spec["url"].startswith("https://"):
            raise ValueError("HTTPS required")
        resp = httpx.get(spec["url"], headers={"X-API-KEY": env(spec["token"])}, timeout=12)
        resp.raise_for_status()
        body = resp.json()
        items = body["items"] if isinstance(body, dict) else body
        signals = []
        for item in items:
            if item["status"] not in ("firing", "resolved"):
                continue
            if item["id"] not in spec["ids"]:
                continue
            signals.append(
                {"resource": item["id"], "rule": "keep", "bad": item["status"] == "firing"}
            )
        return {"signals": signals}
    if info["provider"] == "tencent":
        from cloudops.providers.tencent import read
    elif info["provider"] == "volc":
        from cloudops.providers.volc import read
    elif info["provider"] == "qiniu":
        from cloudops.providers.qiniu_cloud import read
    else:
        raise ValueError("provider")
    return read(info, kind, today)
