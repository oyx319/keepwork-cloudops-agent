import os
from decimal import ROUND_HALF_UP, Decimal

import httpx


def fen(n):
    return int((Decimal(str(n)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def env(name):
    from cloudops.agent_secrets import variables

    if os.environ.get("CLOUDOPS_AGENT_VAULT") and name != "RELEASE_SHA":
        val = variables().get(name)
    else:
        val = os.environ.get(name)
    if not val:
        raise ValueError("configuration missing")
    return val


def get_json(url, token=None, params=None):
    if not url.startswith("https://"):
        raise ValueError("HTTPS required")
    r = httpx.get(
        url,
        params=params,
        headers={"Authorization": "Bearer " + env(token)} if token else {},
        timeout=12,
    )
    r.raise_for_status()
    return r.json()


def probe(url):
    if not url.startswith(("https://", "http://")):
        raise ValueError("invalid URL")
    with httpx.stream("GET", url, timeout=10, trust_env=False) as r:
        size = 0
        for part in r.iter_bytes():
            size += len(part)
            if size >= 8 * 1024 * 1024:
                break
        return {"status": r.status_code, "bytes": size}
