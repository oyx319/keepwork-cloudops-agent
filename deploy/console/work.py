"""Local follow-up log. A review here grants no permission to change a cloud resource."""

import hashlib
import json
import re
import time
from contextvars import ContextVar

import httpx
from fastapi import HTTPException, Request

from cloudops.store import encode

from . import views
from .scope import ACCOUNTS

current_actor = ContextVar("pc_actor", default="系统")
STATES = {
    "new": {"track": "tracking", "submit": "pending"},
    "tracking": {"untrack": "new", "submit": "pending"},
    "pending": {"return": "tracking", "review": "reviewed"},
    "reviewed": {"track": "tracking", "submit": "pending"},
}
TITLES = {
    "track": "开始跟进",
    "untrack": "取消跟进",
    "submit": "提交本地复核",
    "return": "退回跟进",
    "review": "完成本地复核",
}
DDL = """
CREATE TABLE IF NOT EXISTS console_cases (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, state TEXT NOT NULL, version INTEGER NOT NULL,
  signal TEXT NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS console_log (
  seq INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL,
  account TEXT NOT NULL, ref TEXT NOT NULL
);
"""


def setup(store):
    with store.tx() as db:
        db.executescript(DDL)


def log(db, event, account="", ref="", actor=None):
    db.execute(
        "INSERT INTO console_log(at,actor,event,account,ref) VALUES(?,?,?,?,?)",
        (int(time.time()), actor or current_actor.get(), event, account, ref),
    )


def fingerprint(a):
    # Only risk-changing facts invalidate an earlier review. Time-based wording varies daily.
    evidence = [
        a.get("expire"),
        a.get("renewal"),
        a.get("state"),
        a.get("stale"),
        sorted(
            (w["kind"], w["level"], w["title"] if w["kind"] == "费用" else "")
            for w in a["warnings"]
        ),
    ]
    return hashlib.sha256(encode(evidence).encode()).hexdigest()[:24]


def decorate(data):
    for name in ACCOUNTS:
        for a in data["accounts"].get(name, {}).get("assets", []):
            a["signal"] = fingerprint(a)
    return data


def require_local(request):
    if request.headers.get("x-cloudops") != "local":
        raise HTTPException(403, "仅供本机使用")


async def body(request, limit=2048):
    require_local(request)
    if (
        request.headers.get("content-type") != "application/json"
        or not request.headers.get("content-length", "").isdigit()
        or not 0 < int(request.headers["content-length"]) <= limit
    ):
        raise HTTPException(400, "请求格式无效")
    try:
        value = await request.json()
    except (json.JSONDecodeError, UnicodeError):
        raise HTTPException(400, "请求格式无效") from None
    if not isinstance(value, dict):
        raise HTTPException(400, "请求格式无效")
    return value


def collector(timeout):
    # The private collector listens only on a Unix socket. The console mounts
    # the directory read-only and never receives the collector's vault key.
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(uds="/app/bridge/collector.sock", trust_env=False),
        base_url="http://collector",
        timeout=timeout,
        trust_env=False,
        follow_redirects=False,
    )


async def collect(path):
    try:
        async with collector(7) as client:
            res = await client.get(path, headers={"X-CloudOps": "local"})
            res.raise_for_status()
            return res.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "无法核对资源，请稍后重试") from None


async def costs():
    return decorate(await collect("/console/costs"))


def lookup(data, ref):
    if not re.fullmatch("[a-f0-9]{32}", ref):
        raise HTTPException(404, "资源不存在")
    for name in ACCOUNTS:
        context = data["accounts"].get(name, {})
        for item in context.get("assets", []):
            if item.get("id") == ref:
                if context.get("paused") or not context.get("enabled"):
                    raise HTTPException(409, "采集已暂停，不能更新跟进状态")
                return name, item
    raise HTTPException(404, "当前采集范围内没有这个资源")


def transition(store, account, asset, op, payload, actor=None):
    if set(payload) != {"version", "signal"} or type(payload["version"]) is not int:
        raise HTTPException(400, "请检查记录版本")
    signal = fingerprint(asset)
    if payload["signal"] != signal:
        raise HTTPException(409, "风险信息已变更，请刷新复核")
    ref = asset["id"]
    with store.tx() as db:
        row = db.execute("SELECT * FROM console_cases WHERE id=?", (ref,)).fetchone()
        version = row["version"] if row else 0
        if version != payload["version"]:
            raise HTTPException(409, "跟进记录已变更")
        old = row["state"] if row and row["signal"] == signal else "new"
        if op not in STATES[old]:
            raise HTTPException(409, "当前状态不允许此操作")
        if op == "review" and asset.get("stale"):
            raise HTTPException(409, "采集未完成，无法复核")
        state = STATES[old][op]
        db.execute(
            """INSERT INTO console_cases VALUES (?,?,?,?,?,?)
                     ON CONFLICT(id) DO UPDATE SET state=excluded.state,version=excluded.version,
                     signal=excluded.signal,updated=excluded.updated""",
            (ref, account, state, version + 1, signal, int(time.time())),
        )
        log(db, TITLES[op], account, ref, actor)
    return {"state": state, "version": version + 1}


def snapshot(store):
    with store.tx() as db:
        cases = {row["id"]: dict(row) for row in db.execute("SELECT * FROM console_cases")}
        history = [
            dict(row) for row in db.execute("SELECT * FROM console_log ORDER BY seq DESC LIMIT 150")
        ]
    return {"cases": cases, "history": history}


def visible_log(entry, user):
    if "logs" not in user["modules"]:
        return False
    account = entry["account"]
    if account and account not in user["accounts"]:
        return False
    if "members" in user["permissions"]:
        return True
    if entry["event"] in {"请求同步账单", "更新本地预算"}:
        return (
            "billing" in user["permissions"]
            and not entry["ref"]
            and (bool(account) or len(user["accounts"]) == len(ACCOUNTS))
        )
    if account:
        # Never forward an unknown or free-form message to a scoped console.
        if entry["event"] in TITLES.values():
            return "review" in user["modules"] and bool(re.fullmatch("[a-f0-9]{32}", entry["ref"]))
        return (
            "accounts" in user["modules"]
            and not entry["ref"]
            and entry["event"]
            in {
                "请求同步",
                "调整采集范围",
                "暂停采集",
                "恢复采集",
                "验证并设置只读凭据",
                "移除本机只读凭据",
                "重载只读身份",
            }
        )
    return (
        entry["actor"] == user["name"]
        and not entry["ref"]
        and entry["event"] in {"登录后台", "退出后台", "完成激活并登录", "修改密码，所有会话已退出"}
    )


def review_item(item, user):
    safe = views.asset(item, "review")
    if "billing" in user["permissions"]:
        safe["warnings"] = item["warnings"]
        safe["level"] = item.get("level", safe["level"])
    safe["signal"] = fingerprint(safe)
    return safe


def attach(app):
    @app.get("/console/resources/{module}")
    async def resources(module: str, request: Request):
        require_local(request)
        user = request.state.user
        data = await collect("/console/costs")
        result = views.resources(data, user, module)
        if module in {"health", "life"}:
            try:
                accounts = await collect("/console/accounts")
                result["instances"] = views.instances(accounts, user, module)
            except HTTPException:
                result["instances"] = None
        if module == "review":
            cases = snapshot(app.state.store)["cases"]
            for name, account in result["accounts"].items():
                items = []
                for item in data["accounts"][name].get("assets", []):
                    row = review_item(item, user)
                    case = cases.get(item["id"], {})
                    if case.get("account") != name:
                        case = {}
                    row["version"] = case.get("version", 0)
                    row["stateLabel"] = (
                        case["state"] if case.get("signal") == fingerprint(item) else "new"
                    )
                    items.append(row)
                account["assets"] = items
        return result

    @app.get("/console/work")
    def read_work(request: Request):
        require_local(request)
        user = request.state.user
        data = snapshot(app.state.store)
        cases = {}
        if "review" in user["modules"]:
            for ref, case in data["cases"].items():
                if case["account"] in user["accounts"]:
                    if "billing" not in user["permissions"]:
                        case.pop("signal", None)
                    cases[ref] = case
        return {"cases": cases, "history": [r for r in data["history"] if visible_log(r, user)]}

    @app.post("/console/work/{ref}/{op}")
    async def update_work(ref: str, op: str, request: Request):
        payload = await body(request)
        if op not in TITLES:
            raise HTTPException(404)
        user = request.state.user
        data = await costs()
        account, asset = lookup({"accounts": views.select(data["accounts"], user)}, ref)
        if not user["full"]:
            if payload.get("signal") != review_item(asset, user)["signal"]:
                raise HTTPException(409, "风险信息已变更，请刷新复核")
            payload["signal"] = fingerprint(asset)
        return transition(app.state.store, account, asset, op, payload)
