"""Bounded, user-initiated model analysis. Never forward resource labels or raw bills."""

import asyncio
import hashlib
import time
from collections import Counter
from pathlib import Path

from fastapi import HTTPException, Request

from cloudops.rsi.knowledge import SKILLS
from cloudops.store import encode

from . import external, views, work

RULES = {
    "到期": "expiry",
    "费用": "trend",
    "性能": "capacity",
    "优化": "idle",
    "核验": "alert",
    "备份": "alert",
    "关联": "expiry",
    "状态": "alert",
    "网络": "alert",
    "预算": "budget",
}
TIPS = {
    "到期": "先核对到期时间、续费方式和业务负责人。完成审批后再复测到期日。",
    "状态": "核实服务状态、账单和恢复窗口，优先保障数据可恢复。",
    "性能": "对照峰值、请求延迟和容量余量，确认是否持续过载。",
    "优化": "检查其他负载指标、冗余职责与历史峰值，不能只按 CPU 降配。",
    "费用": "先区分续费、新购和按量变化，核对可比账期与明细。",
    "备份": "确认最近恢复点和保留策略，再核对恢复演练结果。",
    "网络": "核对业务归属和绑定状态，不能凭费用推断对公网开放。",
    "核验": "恢复缺失的采集并比对时间，不能据此断言资源已释放。",
    "关联": "与关联实例一起检查续费和备份，避免重复计费。",
    "预算": "核对账单覆盖范围和已配置限额，按财务流程复核。",
}
PROMPT = (
    "你是企业多云运维只读分析员。只根据给定统计和指引，用简体中文给值班员写两到三条具体核查建议，"
    "按紧急程度排序，说明原因、下一步和复测方法。到期优先，不讨论无关风险。"
    "无需复述数字。不要输出思考过程、代码、网址或命令，不得假定根因或宣称已执行操作。"
    "不要写标题，不用 Markdown。总长须在 160 个汉字以内。"
)


def evidence(data, ref="", scope="all", *, financial=True, account_count=None):
    if scope not in (*work.ACCOUNTS, "all"):
        raise HTTPException(400)
    if ref:
        name, item = work.lookup(data, ref)
        if scope not in (name, "all"):
            raise HTTPException(404)
        items = [item]
        names = [name]
    else:
        names = [
            n
            for n in work.ACCOUNTS
            if scope in ("all", n)
            and data["accounts"].get(n, {}).get("enabled")
            and not data["accounts"][n].get("paused")
        ]
        items = [a for n in names for a in data["accounts"][n].get("assets", [])]
    if not items:
        raise HTTPException(409, "范围内没有有效数据")
    signals = Counter()
    for a in items:
        signals.update(
            {w["kind"] for w in a["warnings"] if w["kind"] in RULES and (ref or w["level"] >= 2)}
        )
    current = data["months"][-1]

    def usable(name):
        bill = data["accounts"][name]["history"].get(current, {})
        return bill.get("total") is not None and not bill.get("error") and not bill.get("stale")

    def over_limit(group, key):
        plans = data.get("budgets", {}).get("plans", {})
        plan = plans.get(current) or plans.get("default") or {}
        limit = plan.get("limits", {}).get(key)
        if not limit or not group or not all(usable(n) for n in group):
            return False
        spent = sum(data["accounts"][n]["history"][current]["total"] for n in group)
        return spent * 100 >= limit * plan.get("warning", 100)

    if not ref and financial:
        warnings = sum(over_limit([n], n) for n in names)
        if scope == "all" and set(names) == set(work.ACCOUNTS):
            warnings += int(over_limit(names, "company"))
        if warnings:
            signals["预算"] = warnings

    def expired(a):
        return a.get("days", 9999) < 0 or any(
            w.get("title") == "已过到期时间" for w in a["warnings"]
        )

    independent = [a for a in items if any(w["kind"] == "到期" for w in a["warnings"])]
    snapshot = {
        "范围": "单个资源或计费项" if ref else "多云汇总" if scope == "all" else "单账号",
        "高风险项": sum(a["level"] == 3 for a in items),
        "已到期未核实": sum(expired(a) for a in independent),
        "未来七天独立到期": sum(not expired(a) and a.get("days", 9999) <= 7 for a in independent),
        "风险类别": dict(signals),
        "未纳入的账号": (account_count if account_count is not None else len(work.ACCOUNTS))
        - len(names)
        if not ref and scope == "all"
        else 0,
    }
    if financial:
        snapshot["付费项仅有财务证据"] = sum(
            bool(a.get("direct")) and a.get("coverage") == "finance" for a in items
        )
        snapshot["未取得本月有效账单的账号"] = sum(not usable(n) for n in names)
    if ref:
        a = items[0]
        if a.get("days") is not None and independent:
            snapshot["到期剩余天数"] = int(a["days"])
        if a.get("cpu"):
            snapshot["近七天CPU百分比"] = {k: float(a["cpu"][k]) for k in ("p95", "peak")}
        if financial:
            snapshot["仅财务记录"] = not bool(set(a.get("sources", [])) - {"账单", "消耗"})
    order = sorted(signals, key=lambda k: (k not in ("到期", "状态"), -signals[k], k))
    categories = order[:3] or ["核验"]
    guidance = [TIPS[k] for k in categories]
    return {
        "facts": snapshot,
        "tips": guidance,
        "rules": list(dict.fromkeys(RULES[k] for k in categories)),
    }


OPS = {
    "save": "保存模型配置",
    "test": "测试模型连接",
    "activate": "启用外部模型",
    "disable": "停用外部模型",
    "delete": "删除模型配置",
}


def inputs(info):
    return encode(
        {
            "统计": info["facts"],
            "核查指引": info["tips"],
            "技能": [SKILLS[k] for k in info["rules"]],
        }
    )


class Advisor:
    def __init__(self, root=Path("runtime/private"), transport=None):
        self.profiles = external.Profiles(root)
        self.transport = transport
        self.lock = asyncio.Lock()
        self.cache = {}
        self.last = None
        self.throttle = 0
        self.probe_at = 0

    async def status(self):
        item = self.profiles.current()
        return {
            **self.profiles.public(),
            "mode": "external" if item else "off",
            "ready": bool(item and item["verified"]),
            "model": item["model"] if item else "",
            "last": self.last,
        }

    async def configure(self, op, payload):
        if self.lock.locked():
            raise HTTPException(409, "模型请求进行中，请稍后重试")
        async with self.lock:
            if op == "test":
                self.profiles.check(payload.get("version"))
                if set(payload) != {"id", "version"} or not isinstance(payload.get("id"), str):
                    raise HTTPException(400, "请选择已保存的配置")
                item = self.profiles.value["profiles"].get(payload["id"])
                if not item or not item["key"]:
                    raise HTTPException(400, "请先保存 API Key")
                if time.monotonic() < self.probe_at:
                    raise HTTPException(429, "请稍后再试")
                self.probe_at = time.monotonic() + 3
                started = time.monotonic()
                _, err = await external.invoke(
                    item, "You are a connection check.", external.TEST_INPUT, self.transport, True
                )
                self.profiles.tested(item, not err)
                result = {
                    "id": item["id"],
                    "ok": not err,
                    "error": err,
                    "elapsed": round(1000 * (time.monotonic() - started)),
                }
            else:
                identity = self.profiles.change(op, payload)
                result = {"id": identity, "ok": True}
            self.cache.clear()
            self.last = None
            return result

    def preview(self, info):
        item = self.profiles.current()
        content = inputs(info)
        if item:
            target, _, body = external.request_spec(item, PROMPT, content, False)
        else:
            target, body = "", {"instructions": PROMPT, "input": content}
        stamp = hashlib.sha256(
            encode([target, body, self.profiles.value["version"]]).encode()
        ).hexdigest()
        return {"destination": target, "body": body, "stamp": stamp, "ready": bool(item)}

    async def explain(self, info, stamp=None):
        # One outbound request at a time. Do not queue behind a configuration switch.
        if self.lock.locked():
            raise HTTPException(429, "已有模型请求进行中")
        async with self.lock:
            item = self.profiles.current()
            preview = self.preview(info)
            if item and stamp != preview["stamp"]:
                raise HTTPException(409, "模型配置或采样已变化，请重新预览")
            stamp = preview["stamp"]
            cached = self.cache.get(stamp)
            if cached and time.time() - cached["at"] < 900:
                return {**cached, "cached": True}
            record = {
                "model": item["model"] if item else "",
                "at": int(time.time()),
                "text": "",
                "cached": False,
                "ok": False,
                "error": "",
            }
            if not item:
                record["error"] = "请先在 AI 与钉钉中配置、测试并启用外部模型"
            elif time.monotonic() < self.throttle:
                raise HTTPException(429, "请求过于频繁")
            else:
                self.throttle = time.monotonic() + 10
                output, error = await external.invoke(item, PROMPT, inputs(info), self.transport)
                record.update(text=output, ok=not error, error=error)
                if not error:
                    if len(self.cache) >= 100:
                        self.cache.pop(next(iter(self.cache)))
                    self.cache[stamp] = record
            self.last = {k: record[k] for k in ("at", "ok", "error")}
            return record


def attach(app):
    @app.post("/console/models/{op}")
    async def configure(op: str, request: Request):
        if op not in OPS:
            raise HTTPException(404)
        payload = await work.body(request, limit=6144)
        result = await app.state.advisor.configure(op, payload)
        with app.state.store.tx() as db:
            work.log(db, OPS[op] + ("" if result["ok"] else "未通过"))
        return result

    @app.post("/console/advice/preview")
    @app.post("/console/advice")
    async def advice(request: Request):
        payload = await work.body(request)
        ref = payload.get("ref", "")
        if not set(payload) <= {"ref", "scope", "stamp"} or not isinstance(ref, str):
            raise HTTPException(400)
        user = request.state.user
        target = payload.get("scope", "all")
        if target not in (*work.ACCOUNTS, "all"):
            raise HTTPException(400)
        if target != "all" and target not in user["accounts"]:
            raise HTTPException(403)
        if ref and not set(user["modules"]) & {
            "events",
            "life",
            "health",
            "opt",
            "security",
            "review",
        }:
            raise HTTPException(403)
        data = await work.costs()
        info = evidence(
            data if user["full"] else views.advice(data, user),
            ref,
            target,
            financial="billing" in user["permissions"],
            account_count=len(user["accounts"]),
        )
        if request.url.path.endswith("/preview"):
            return {**app.state.advisor.preview(info), **info}
        result = await app.state.advisor.explain(info, payload.get("stamp"))
        with app.state.store.tx() as db:
            work.log(db, "模型生成建议" if result["ok"] else "仅规则建议", ref=ref)
        return {**result, **info}
