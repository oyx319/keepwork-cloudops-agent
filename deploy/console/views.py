"""Console response projections. Never expose unscoped collector snapshots to a browser."""

from . import scope


def fields(data, *keys):
    return {key: data[key] for key in keys if key in data}


def select(data, user):
    return fields(data, *user["accounts"])


def instances(data, user, module):
    """Selected-region counts also cover ECS accounts without an all-region inventory."""
    result = {}
    for item in data["accounts"]:
        key = item["id"]
        if key not in user["accounts"] or "instances" not in item.get("scopes", []):
            continue
        check = item.get("results", {}).get("instances", {})
        value = check.get("value") or {}
        row = {
            **fields(item, "region", "paused"),
            "at": check.get("at"),
            "failed": bool(check.get("error")),
            **fields(value, "total"),
        }
        if module == "health":
            row.update(fields(value, "running"))
        elif module == "life":
            row.update(fields(value, "expires"))
        result[key] = row
    return result


def account_status(data, user):
    financial = "billing" in user["permissions"]
    admin = "credentials" in user["permissions"]
    result = {"accounts": []}
    for item in data["accounts"]:
        if item["id"] not in user["accounts"]:
            continue
        row = fields(
            item,
            "id",
            "encrypted",
            "source",
            "regions",
            "region",
            "issue",
            "paused",
            "busy",
            "next",
        )
        if admin:
            row.update(fields(item, "revision"))
        checks = item.get("results", {})
        row["scopes"] = [
            k for k in item.get("scopes", []) if financial or admin or k == "instances"
        ]
        row["results"] = fields(checks, "balance", "bill") if financial else {}
        if "instances" in checks:
            instances = checks["instances"]
            summary = fields(instances, "at", "attempt", "error")
            if isinstance(instances.get("value"), dict):
                summary["value"] = fields(instances["value"], "total", "running")
                if "life" in user["modules"]:
                    summary["value"].update(fields(instances["value"], "expires"))
            row["results"]["instances"] = summary
        row["checked"] = max((r.get("at") or 0 for r in checks.values()), default=0)
        row["healthy"] = bool(checks) and all(
            r.get("at") and not r.get("error") for r in checks.values()
        )
        result["accounts"].append(row)
    if financial:
        result.update(fields(data, "period"))
        result["archive"] = select(data.get("archive", {}), user)
        if len(user["accounts"]) == len(scope.ACCOUNTS):
            result.update(fields(data, "archiveError"))
    return result


def budgets(data, user):
    keys = list(user["accounts"])
    if len(keys) == len(scope.ACCOUNTS):
        keys.append("company")
    return {
        "rev": data["rev"],
        "plans": {
            m: {"limits": fields(plan["limits"], *keys), "warning": plan["warning"]}
            for m, plan in data["plans"].items()
        },
    }


def progress(data, user):
    queued = data.get("queued", False)
    if isinstance(queued, list):
        queued = bool(set(queued) & set(user["accounts"]))
    return {
        **fields(data, "revision", "as_of"),
        "queued": queued,
        "active": [n for n in data.get("active", []) if n in user["accounts"]],
    }


def costs(data, user):
    accounts = select(data["accounts"], user)
    if not user["full"]:
        # The finance module needs the ledger, not the separate operational inventory.
        accounts = {name: fields(a, "paused", "enabled", "history") for name, a in accounts.items()}
    return {
        **progress(data, user),
        "months": data["months"],
        "accounts": accounts,
        "budgets": budgets(data["budgets"], user),
    }


KINDS = {
    "health": {"状态", "性能", "核验"},
    "life": {"到期", "关联", "备份"},
    "security": {"网络", "状态", "备份"},
    "opt": {"优化", "性能"},
}
OPERATIONAL = set.union(*KINDS.values())
CHECKS = {"缺少到期日", "采集未完成", "CPU 样本不足"}


def asset(item, module):
    # No raw evidence, bill deltas, accounting tags, attachments or inherited severity.
    row = fields(item, "id", "product", "region", "ref", "name", "state", "stale")
    if module in {"events", "life", "review"}:
        row.update(fields(item, "renewal", "expire", "days"))
    if module in {"events", "health", "opt", "review"} and item.get("cpu"):
        row["cpu"] = fields(item["cpu"], "p95", "peak")
    allowed = KINDS.get(module, OPERATIONAL)
    warnings = [
        fields(w, "kind", "level", "title", "action")
        for w in item.get("warnings", [])
        if w.get("kind") in allowed and (w["kind"] != "核验" or w.get("title") in CHECKS)
    ]
    row["warnings"] = warnings
    row["level"] = max((w["level"] for w in warnings), default=0)
    return row


def resources(data, user, module):
    result = {}
    for name, account in select(data["accounts"], user).items():
        public = fields(account, "enabled", "paused")
        public["at"] = account.get("inventory", {}).get("at")
        if module == "review":
            result[name] = public
            continue
        items = [asset(a, module) for a in account.get("assets", [])]
        if module == "overview":
            public.update(
                count=len(items),
                regions=len({a.get("region") for a in items if a.get("region")}),
                critical=sum(a["level"] == 3 for a in items),
                attention=sum(a["level"] >= 2 for a in items),
            )
        else:
            public["assets"] = items
        result[name] = public
    return {"accounts": result, "as_of": data.get("as_of")}


def advice(data, user):
    result = {"accounts": {}, "months": data["months"]}
    financial = "billing" in user["permissions"]
    if financial:
        result["budgets"] = budgets(data["budgets"], user)
    allowed = set(user["modules"]) & set(scope.RESOURCES)
    kinds = set.union(*(KINDS.get(m, OPERATIONAL) for m in allowed)) if allowed else set()
    for name, account in select(data["accounts"], user).items():
        public = fields(account, "enabled", "paused")
        if financial:
            public["history"] = account.get("history", {})
        items = []
        # Link access alone never opens the detailed operational modules.
        for a in account.get("assets", []):
            safe = asset(a, "review")
            safe["warnings"] = [w for w in safe["warnings"] if w["kind"] in kinds]
            if financial:
                safe.update(fields(a, "direct", "coverage", "sources"))
                safe["warnings"].extend(w for w in a["warnings"] if w["kind"] == "费用")
            if not allowed & {"health", "opt", "review", "events"}:
                safe.pop("cpu", None)
            safe["level"] = max((w["level"] for w in safe["warnings"]), default=0)
            items.append(safe)
        public["assets"] = items
        result["accounts"][name] = public
    return result
