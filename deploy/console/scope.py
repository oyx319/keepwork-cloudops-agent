"""Explicit, finite console grants. Role capabilities are a ceiling, never client input."""

import json

from fastapi import HTTPException

ACCOUNTS = ("xiong1", "xiong2", "volc", "qiniu")
RESOURCES = ("overview", "events", "health", "life", "security", "opt", "review")
MODULES = (
    "overview",
    "accounts",
    "events",
    "health",
    "cost",
    "life",
    "security",
    "opt",
    "rsi",
    "links",
    "review",
    "logs",
    "users",
    "pc",
)
FINANCIAL = {"admin", "finance"}
ROLES = {
    "viewer": {"read"},
    "finance": {"read", "billing", "budget", "billing_sync", "review"},
    "ops": {"read", "sync", "track", "advice", "rsi", "drill", "replay"},
}
ROLES["admin"] = set.union(*ROLES.values()) | {"credentials", "integrations", "members"}
CAPABILITIES = {
    "accounts": {"sync", "credentials"},
    "links": {"advice", "replay", "integrations"},
    "cost": {"billing", "budget", "billing_sync"},
    "review": {"review", "track"},
    "rsi": {"rsi"},
    "pc": {"drill"},
    "users": {"members"},
}


def defaults(role):
    """Only for the bootstrap administrator and the one-time legacy migration."""
    return {
        "accounts": list(ACCOUNTS),
        "modules": [
            m
            for m in MODULES
            if (m != "cost" or role in FINANCIAL) and (m != "users" or role == "admin")
        ],
    }


def grants(role, accounts, modules):
    choices = defaults(role)
    result = {}
    for key, values in (("accounts", accounts), ("modules", modules)):
        if (
            not isinstance(values, list)
            or any(v not in choices[key] for v in values)
            or len(values) != len(set(values))
        ):
            raise HTTPException(400, "请检查云账号、模块和角色的授权范围")
        result[key] = [v for v in choices[key] if v in values]
    if "users" in modules and result != choices:
        raise HTTPException(400, "只有拥有全部账号和模块的管理员可管理成员")
    return result


def stored(row):
    try:
        return grants(
            row["role"], json.loads(row["accounts_json"]), json.loads(row["modules_json"])
        )
    except (ValueError, TypeError, HTTPException):
        # Invalid persisted grants must never broaden visibility.
        return {"accounts": [], "modules": []}


def principal(row):
    role = row["role"]
    result = stored(row)
    all_accounts = result["accounts"] == list(ACCOUNTS)
    permitted = {"read"}
    for module in result["modules"]:
        permitted.update(CAPABILITIES.get(module, set()))
    if not all_accounts:
        permitted.discard("integrations")  # Shared model and robot configuration affects everyone.
    if not set(result["modules"]) & {*RESOURCES, "cost"}:
        permitted.discard("advice")
    if not result["accounts"]:
        permitted -= {
            "advice",
            "billing",
            "budget",
            "billing_sync",
            "sync",
            "credentials",
            "track",
            "review",
        }
    return {
        **result,
        "permissions": sorted(permitted & ROLES[role]),
        "full": all_accounts and set(MODULES) - {"users"} <= set(result["modules"]),
    }


def permits(user, path):
    """Module, object and role checks are cumulative; the router checks the HTTP verb."""
    modules = user["modules"]
    if path == "/local-status":
        return "pc" in modules
    if path == "/console/work":
        return "review" in modules or "logs" in modules
    if path.startswith("/console/accounts/"):
        return path.split("/")[3] in user["accounts"]
    if path.startswith("/console/resources/"):
        return path.split("/")[-1] in modules
    if path == "/console/accounts":
        return "accounts" in modules
    if path.startswith("/console/costs"):
        return "billing" in user["permissions"]
    if path == "/console/links":
        return "links" in modules
    if path in {"/console/knowledge", "/console/learning"}:
        return "rsi" in modules
    return True
