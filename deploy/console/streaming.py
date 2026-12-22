"""Verified single-chat commands and a local, network-free DingTalk Stream test path."""

import asyncio
import json
import os
import re
import time
from urllib.parse import urlsplit

import dingtalk_stream as ding
import httpx
from fastapi import HTTPException, Request

from cloudops.policies.access import can_read, require, verify_sender
from cloudops.store import encode

from . import work

ROLES = ("viewer", "ops", "finance", "admin")
SIMULATIONS = (
    "概览",
    "账单",
    "风险",
    "跟进",
    "群消息",
    "跨账号",
    "身份不符",
    "过期消息",
    "重复回调",
    "云端变更",
)
LABELS = {"xiong1": "腾讯云一号", "xiong2": "腾讯云二号", "volc": "火山引擎", "qiniu": "七牛云"}
DENIAL = "身份、权限或请求校验未通过"
REPEAT = "该消息已处理，请查看最新状态"
READ_ONLY = "本机只读，不能通过机器人执行云端变更"
HELP = "可用指令为 概览、账单、风险，后接账号别名。跟进 后接告警编号，仅登记本地跟进。"


def allowed(cfg, actor, name, kind):
    return can_read(cfg, actor, {"account": name, "category": kind})


class Router:
    def __init__(self, cfg, store, fetch):
        self.cfg = cfg
        self.store = store
        self.fetch = fetch
        self.seen = set()
        self.tracked = []

    def reserve(self, msg):
        if self.store is None:
            if msg in self.seen:
                return False
            self.seen.add(msg)
            return True
        with self.store.tx() as db:
            return bool(
                db.execute(
                    "INSERT OR IGNORE INTO receipts VALUES(?,?)",
                    ("console:" + msg, int(time.time())),
                ).rowcount
            )

    async def answer(self, payload):
        actor = verify_sender(self.cfg, payload.get("senderCorpId"), payload.get("senderStaffId"))
        if payload.get("conversationType") != "1":
            return "仅支持企业内授权单聊，群聊不披露事件信息"
        if payload.get("msgtype") != "text":
            return HELP
        mid = payload["msgId"]
        if (
            not isinstance(mid, str)
            or not 1 <= len(mid) <= 300
            or abs(int(time.time()) - int(payload["createAt"]) // 1000) > 300
        ):
            raise PermissionError
        text = payload["text"]["content"]
        if not isinstance(text, str) or len(text) > 140:
            raise PermissionError
        if not self.reserve(mid):
            return REPEAT
        parts = text.strip().split()
        if not parts or parts[0] == "帮助":
            return HELP
        op = parts[0]
        if op in ("续费", "执行", "批准", "拒绝", "付款", "释放", "重启", "关机", "删除"):
            return READ_ONLY
        if len(parts) != 2:
            return HELP
        target = parts[1]
        if op == "跟进":
            if not re.fullmatch("[a-f0-9]{32}", target):
                raise PermissionError
            data = await self.fetch()
            name, asset = work.lookup(data, target)
            require(self.cfg, actor, name, "ops")
            if not self.visible(actor, name, asset):
                raise PermissionError
            if self.store is not None:
                record = work.snapshot(self.store)["cases"].get(target, {})
                work.transition(
                    self.store,
                    name,
                    asset,
                    "track",
                    {"version": record.get("version", 0), "signal": work.fingerprint(asset)},
                    actor="钉钉 · 运维",
                )
            else:
                self.tracked.append(target)
            return "已登记跟进，未执行变更"
        if target not in LABELS:
            raise PermissionError
        kind = {"概览": "health", "风险": "security", "账单": "cost"}.get(op)
        if not kind:
            return HELP
        if not allowed(self.cfg, actor, target, kind):
            raise PermissionError
        data = await self.fetch()
        a = data["accounts"].get(target)
        if not a or not a["enabled"] or a.get("paused"):
            return "采集暂停或未配置"
        name = LABELS[target]
        if op == "账单":
            month = data["months"][-1]
            h = a["history"].get(month, {})
            if h.get("total") is None or h.get("error"):
                return name + " 本月账单暂不可用"
            return f"{name} {month} 已出账金额 ¥{h['total'] / 100:.2f}，月末按最终结算核对"
        if op == "概览":
            return (
                name
                + " · 只读采集已启用，采集时间戳 "
                + str(a.get("inventory", {}).get("at") or "暂缺")
            )
        public = [
            x for x in a.get("assets", []) if x["level"] >= 2 and self.visible(actor, target, x)
        ]
        public.sort(key=lambda x: (-x["level"], x.get("days", 9999)))
        return "\n".join(
            [
                name + f" · 待复核及高风险 {len(public)} 项",
                *[
                    f"{item['id']} · {item['warnings'][0]['kind']} · {'高风险' if item['level'] == 3 else '需复核'}"
                    for item in public[:5]
                ],
            ]
        )

    def visible(self, actor, name, asset):
        return allowed(self.cfg, actor, name, "security") and (
            not any(w["kind"] in ("预算", "费用") for w in asset["warnings"])
            or allowed(self.cfg, actor, name, "cost")
        )


class Handler(ding.ChatbotHandler):
    def __init__(self, router, reply):
        super().__init__()
        self.router = router
        self.reply = reply

    async def process(self, callback):
        try:
            answer = await self.router.answer(callback.data)
        except (
            KeyError,
            TypeError,
            ValueError,
            PermissionError,
            AttributeError,
            HTTPException,
            OverflowError,
        ):
            answer = DENIAL
        try:
            await self.reply(callback.data, answer)
        except (httpx.HTTPError, ValueError, TypeError):
            if self.router.store:
                with self.router.store.tx() as db:
                    work.log(db, "单聊回复未确认", actor="钉钉")
        return ding.AckMessage.STATUS_OK, "OK"


async def direct_reply(payload, text):
    # The Stream SDK verifies the subscription. Restrict the reply target independently.
    if not isinstance(payload, dict) or payload.get("conversationType") != "1" or text == DENIAL:
        return
    url = payload.get("sessionWebhook", "")
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or u.netloc != "oapi.dingtalk.com"
        or u.path != "/robot/sendBySession"
        or not u.query
    ):
        raise ValueError("invalid callback")
    async with httpx.AsyncClient(timeout=6, trust_env=False, follow_redirects=False) as c:
        res = await c.post(url, json={"msgtype": "text", "text": {"content": text}})
        res.raise_for_status()
        if res.json().get("errcode") != 0:
            raise ValueError("delivery not confirmed")


def subscribe(app):
    cfg = app.state.cfg
    # Deliberately separate opt-in. Never drain the main agent's historical notice queue.
    if cfg.get("console_stream") is not True:
        return None
    if cfg.get("dingtalk") or cfg.get("live_actions") or cfg.get("stream_replies") is not True:
        raise ValueError("require isolated read-only session and explicit replies")
    if cfg.get("corp") in (None, "", "replace-me") or not any(
        u.get("role") == "admin" for u in cfg.get("users", {}).values()
    ):
        raise ValueError("missing tenant or role mapping")
    client = ding.DingTalkStreamClient(
        ding.Credential(os.environ["DING_CLIENT_ID"], os.environ["DING_CLIENT_SECRET"])
    )
    client.logger.disabled = True
    client.register_callback_handler(
        ding.ChatbotMessage.TOPIC, Handler(Router(cfg, app.state.store, work.costs), direct_reply)
    )
    return asyncio.create_task(client.start())


async def replay(scenario, role):
    # Synthetic fixture only. No live credential, tenant, contacts, webhooks or cloud calls.
    if scenario not in SIMULATIONS or role not in ROLES:
        raise HTTPException(400, "选择回放场景和角色")
    records = []
    cfg = {"corp": "sandbox", "users": {"tester": {"role": role, "accounts": ["xiong1"]}}}
    ref = "b" * 32

    async def data():
        a = {
            "enabled": True,
            "history": {"2030-01": {"total": 12345}},
            "inventory": {"at": 1893456000},
            "assets": [{"id": ref, "level": 3, "warnings": [{"kind": "到期", "level": 3}]}],
        }
        return {"months": ["2030-01"], "accounts": {"xiong1": a, "xiong2": a}}

    async def capture(payload, answer):
        records.append(answer)

    router = Router(cfg, None, data)
    handler = Handler(router, capture)
    commands = {
        "账单": "账单 xiong1",
        "风险": "风险 xiong1",
        "跟进": "跟进 " + ref,
        "重复回调": "跟进 " + ref,
        "跨账号": "风险 xiong2",
        "云端变更": "续费 xiong1",
    }
    payload = {
        "senderCorpId": "invalid" if scenario == "身份不符" else "sandbox",
        "senderStaffId": "tester",
        "conversationType": "2" if scenario == "群消息" else "1",
        "msgId": "demo",
        "msgtype": "text",
        "createAt": int(time.time() - (601 if scenario == "过期消息" else 0)) * 1000,
        "text": {"content": commands.get(scenario, "概览 xiong1")},
    }
    # Exercise the SDK dispatcher and its protocol acknowledgment, entirely in memory.
    receipts = []

    class LocalSocket:
        async def send(self, frame):
            item = json.loads(frame)
            if item["code"] != ding.AckMessage.STATUS_OK or item["headers"]["messageId"] != "local":
                raise ValueError("Stream acknowledgment mismatch")
            receipts.append(item["code"])

    client = ding.DingTalkStreamClient(ding.Credential("local", "local"))
    client.register_callback_handler(ding.ChatbotMessage.TOPIC, handler)
    client.websocket = LocalSocket()
    frame = {
        "type": ding.CallbackMessage.TYPE,
        "headers": {"topic": ding.ChatbotMessage.TOPIC, "messageId": "local"},
        "data": encode(payload),
    }
    await client.route_message(frame)
    if scenario == "重复回调":
        await client.route_message(frame)
    if len(receipts) != len(records) or not receipts:
        raise ValueError("missing protocol receipt")
    return {
        "scenario": scenario,
        "role": role,
        "reply": records[-1],
        "simulated": True,
        "acks": len(receipts),
        "local_changes": len(router.tracked),
        "sent": False,
    }


def attach(app):
    @app.get("/console/links")
    async def links(request: Request):
        work.require_local(request)
        task = app.state.console_stream
        return {
            "ai": await app.state.advisor.status(),
            "ding": {
                "scenarios": SIMULATIONS,
                "roles": ROLES,
                "mode": "local" if task is None else "stopped" if task.done() else "subscribed",
            },
        }

    @app.post("/console/stream/replay")
    async def dry_run(request: Request):
        item = await work.body(request)
        if set(item) != {"scenario", "role"}:
            raise HTTPException(400)
        result = await replay(**item)
        with app.state.store.tx() as db:
            work.log(db, "本地机器人回放 · " + item["scenario"])
        return result
