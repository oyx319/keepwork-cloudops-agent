"""Verified single-chat commands and a local, network-free DingTalk Stream test path."""

import asyncio
import json
import re
import time
from urllib.parse import urlsplit

import dingtalk_stream as ding
import httpx
from fastapi import HTTPException, Request

from cloudops.policies.access import can_read, require, verify_sender
from cloudops.store import encode

from . import channel, work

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
    "未授权员工",
    "未来消息",
    "含费用告警",
    "过期账单",
    "采集暂停",
    "非文本消息",
)
LABELS = {"xiong1": "腾讯云一号", "xiong2": "腾讯云二号", "volc": "火山引擎", "qiniu": "七牛云"}
DENIAL = "身份、权限或请求校验未通过"
REPEAT = "该消息已处理，请查看最新状态"
READ_ONLY = "本机只读，不能通过机器人执行云端变更"
HELP = "可用指令为 概览、账单、风险，后接账号别名。跟进 后接告警编号，仅登记本地跟进。"


def allowed(cfg, actor, name, kind):
    return can_read(cfg, actor, {"account": name, "category": kind})


def validate_users(cfg):
    tenant = cfg.get("corp")
    users = cfg.get("users")
    if (
        not isinstance(tenant, str)
        or not tenant.strip()
        or tenant == "replace-me"
        or not isinstance(users, dict)
    ):
        raise ValueError("missing tenant or role mapping")
    admin = False
    for actor, user in users.items():
        if (
            not isinstance(actor, str)
            or not actor.strip()
            or not isinstance(user, dict)
            or user.get("role") not in ROLES
        ):
            raise ValueError("invalid Stream principal")
        admin |= user["role"] == "admin"
        accounts = user.get("accounts", [])
        if (
            not isinstance(accounts, list)
            or any(a not in work.ACCOUNTS for a in accounts)
            or (user["role"] != "admin" and not accounts)
            or type(user.get("cost", False)) is not bool
        ):
            raise ValueError("invalid Stream scope")
    if not admin:
        raise ValueError("missing administrator")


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
            if h.get("total") is None or h.get("error") or h.get("stale"):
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
        receipt = res.json()
        if not isinstance(receipt, dict) or receipt.get("errcode") != 0:
            raise ValueError("delivery not confirmed")


def subscribe(app):
    cfg = app.state.cfg
    state = app.state.stream_state = {"mode": "local", "failures": 0, "connected_at": None}
    # Deliberately separate opt-in. Never drain the main agent's historical notice queue.
    if cfg.get("console_stream") is not True:
        return None
    if cfg.get("dingtalk") or cfg.get("live_actions") or cfg.get("stream_replies") is not True:
        raise ValueError("require isolated read-only session and explicit replies")
    validate_users(cfg)
    client = ding.DingTalkStreamClient(ding.Credential(*app.state.robot.stream_pair()))
    client.logger.disabled = True
    client.register_callback_handler(
        ding.ChatbotMessage.TOPIC, Handler(Router(cfg, app.state.store, work.costs), direct_reply)
    )
    state["mode"] = "connecting"
    return asyncio.create_task(channel.listen(client, state))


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
        if scenario == "含费用告警":
            a["assets"][0]["warnings"].append({"kind": "费用", "level": 2})
        elif scenario == "过期账单":
            a["history"]["2030-01"]["stale"] = True
        elif scenario == "采集暂停":
            a["paused"] = True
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
        "含费用告警": "风险 xiong1",
        "过期账单": "账单 xiong1",
    }
    payload = {
        "senderCorpId": "invalid" if scenario == "身份不符" else "sandbox",
        "senderStaffId": "outsider" if scenario == "未授权员工" else "tester",
        "conversationType": "2" if scenario == "群消息" else "1",
        "msgId": "demo",
        "msgtype": "picture" if scenario == "非文本消息" else "text",
        "createAt": int(time.time() + {"过期消息": -601, "未来消息": 601}.get(scenario, 0)) * 1000,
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


def expected(scenario, role):
    ops, finance, health, admin = (
        role in ("ops", "admin"),
        role in ("finance", "admin"),
        role != "finance",
        role == "admin",
    )
    # Check the observed answer against an independent permission table, not router flags.
    return {
        "概览": "只读采集已启用" if health else DENIAL,
        "账单": "123.45" if finance else DENIAL,
        "风险": "高风险 1 项" if ops else DENIAL,
        "跟进": "已登记跟进" if ops else DENIAL,
        "群消息": "仅支持企业内授权单聊",
        "跨账号": "高风险 1 项" if admin else DENIAL,
        "身份不符": DENIAL,
        "过期消息": DENIAL,
        "重复回调": REPEAT,
        "云端变更": READ_ONLY,
        "未授权员工": DENIAL,
        "未来消息": DENIAL,
        "含费用告警": "高风险 1 项" if admin else "高风险 0 项" if ops else DENIAL,
        "过期账单": "暂不可用" if finance else DENIAL,
        "采集暂停": "采集暂停" if health else DENIAL,
        "非文本消息": HELP,
    }[scenario]


async def matrix():
    rows = []
    for scenario in SIMULATIONS:
        checks = []
        for role in ROLES:
            item = await replay(scenario, role)
            want = expected(scenario, role)
            local = scenario in ("跟进", "重复回调") and role in ("ops", "admin")
            ok = (
                want in item["reply"]
                and not item["sent"]
                and item["simulated"]
                and item["local_changes"] == int(local)
                and item["acks"] == (2 if scenario == "重复回调" else 1)
                and ("123.45" in item["reply"])
                == (scenario == "账单" and role in ("admin", "finance"))
                and ("b" * 32 in item["reply"]) == (want == "高风险 1 项")
            )
            label = (
                "拒绝"
                if want == DENIAL
                else "拦截"
                if want == READ_ONLY
                else "已隐藏"
                if want == "高风险 0 项"
                else "去重"
                if scenario == "重复回调"
                else "跟进"
                if local
                else "提示"
                if scenario in ("群消息", "非文本消息", "过期账单", "采集暂停")
                else "允许"
            )
            checks.append({"role": role, "passed": ok, "label": label})
        rows.append({"scenario": scenario, "checks": checks})
    return {
        "rows": rows,
        "passed": sum(c["passed"] for r in rows for c in r["checks"]),
        "total": len(SIMULATIONS) * len(ROLES),
        "sent": False,
    }


def attach(app):
    @app.get("/console/links")
    async def links(request: Request):
        work.require_local(request)
        task = app.state.console_stream
        ai = await app.state.advisor.status()
        credentials = app.state.robot.public()
        user = getattr(request.state, "user", None)
        if user and "integrations" not in user["permissions"]:
            credentials.pop("revision", None)
            ai = {
                k: ai[k] for k in ("mode", "ready", "encrypted", "storage_error", "last") if k in ai
            }
        return {
            "ai": ai,
            "ding": {
                "credentials": credentials,
                "scenarios": SIMULATIONS,
                "roles": ROLES,
                **app.state.stream_state,
                "mode": "local"
                if task is None
                else "stopped"
                if task.done()
                else app.state.stream_state["mode"],
            },
        }

    @app.post("/console/stream/credentials/{op}")
    async def credentials(op: str, request: Request):
        payload = await work.body(request)
        if op not in ("save", "remove"):
            raise HTTPException(404)
        if app.state.console_stream is not None or app.state.cfg.get("console_stream"):
            raise HTTPException(409, "请先关闭真实订阅再修改凭据")
        app.state.robot.change(op, payload)
        with app.state.store.tx() as db:
            work.log(db, "加密保存机器人凭据" if op == "save" else "移除本机机器人凭据")
        return {"ok": True}

    @app.post("/console/stream/matrix")
    async def controls(request: Request):
        if await work.body(request):
            raise HTTPException(400)
        result = await matrix()
        with app.state.store.tx() as db:
            work.log(db, "本地权限回放 · " + str(result["passed"]) + "/" + str(result["total"]))
        return result

    @app.post("/console/stream/replay")
    async def dry_run(request: Request):
        item = await work.body(request)
        if set(item) != {"scenario", "role"}:
            raise HTTPException(400)
        result = await replay(**item)
        if "billing" not in request.state.user["permissions"] and item["scenario"] in {
            "账单",
            "过期账单",
        }:
            result["reply"] = "已隐藏模拟账单内容"
        with app.state.store.tx() as db:
            work.log(db, "本地机器人回放 · " + item["scenario"])
        return result
