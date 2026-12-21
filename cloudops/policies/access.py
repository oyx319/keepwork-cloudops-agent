"""Principals come from the authenticated Stream session, never from chat text."""


def role(cfg, actor, account):
    user = cfg.get("users", {}).get(actor, {})
    current = user.get("role")
    if current == "admin":
        return current
    if current not in {"ops", "finance", "viewer"} or account not in user.get("accounts", []):
        raise PermissionError("account not authorized")
    return current


def require(cfg, actor, account, *roles):
    if role(cfg, actor, account) not in ("admin", *roles):
        raise PermissionError("role not authorized")


def can_read(cfg, actor, row):
    try:
        r = role(cfg, actor, row["account"])
    except PermissionError:
        return False
    if r == "admin":
        return True
    if row["category"] == "cost":
        return r == "finance" or (r == "ops" and cfg["users"][actor].get("cost", False))
    if row["category"] == "security":
        return r == "ops"
    return r in {"ops", "viewer"}


def verify_sender(cfg, corp, staff):
    if not corp or not staff or corp != cfg.get("corp") or staff not in cfg.get("users", {}):
        raise PermissionError("unknown sender")
    return staff
