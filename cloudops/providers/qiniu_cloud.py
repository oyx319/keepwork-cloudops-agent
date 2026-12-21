from datetime import timedelta
from decimal import Decimal

import httpx
import qiniu

from cloudops.providers.common import env, fen


def billing(info, path):
    url = "https://api.qiniu.com/billing-api/v1/" + path
    mime = "application/x-www-form-urlencoded"
    auth = qiniu.QiniuMacAuth(env(info["ak"]), env(info["sk"]))
    token = auth.token_of_request("GET", "api.qiniu.com", url, "", mime)
    r = httpx.get(
        url, headers={"Content-Type": mime, "Authorization": "Qiniu " + token}, timeout=15
    )
    r.raise_for_status()
    body = r.json()
    return body.get("data", body) if isinstance(body, dict) else body


def cdn(info, write=False):
    prefix = "write_" if write else ""
    manager = qiniu.CdnManager(qiniu.Auth(env(info[prefix + "ak"]), env(info[prefix + "sk"])))
    manager.server = "https://fusion.qiniuapi.com"
    return manager


def read(info, kind, today):
    if kind == "traffic":
        day = (today - timedelta(days=1)).isoformat()
        body, response = cdn(info).get_flux_data(info["domains"], day, day, "day")
        if response.status_code != 200 or body.get("code", 200) != 200:
            raise ValueError("traffic unavailable")
        return {"traffic": {"day": day, "domains": body["data"]}}
    if kind == "balance":
        b = billing(info, "account/balance-overview")
        raw = b.get("available_balance", b.get("cash_balance"))
        return {"balance": fen(Decimal(str(raw)) / 100000000)}
    if kind != "bill":
        raise ValueError(kind)
    start = today.replace(day=1)
    end = today + timedelta(days=1)
    data = billing(info, f"bill/overview?start={start}T00:00:00&end={end}T00:00:00")
    items = data.get("items", data.get("list", [data])) if isinstance(data, dict) else data
    return {
        "period": today.strftime("%Y-%m"),
        "spent": fen(sum(Decimal(str(i["fee"])) for i in items) / 100000000),
    }
