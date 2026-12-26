"""Commands are only accepted through an authenticated DingTalk Stream subscription."""

import asyncio
import json
import time

import httpx

from cloudops.policies.access import can_read, require, verify_sender
from cloudops.providers.common import env
from cloudops.store import audit, encode, one
from cloudops.workflows.approval import Approvals


def action_text(a, *, financial=False):
    plan = json.loads(a["plan"])
    quote = (
        f"一次 ¥{plan['once_fen'] / 100:.2f} 月增 ¥{plan['monthly_fen'] / 100:.2f} "
        if financial
        else ""
    )
    return (
        f"{a['account']} / {plan['env']} · {a['id']} · {a['state']}\n"
        f"{plan['route']} {encode(plan['target'])}\n{quote}事件 {a['incident']}"
    )


def command(store, cfg, actor, text):
    parts = text.strip().split()
    if not parts:
        return "帮助"
    op, *args = parts
    if op == "帮助":
        return "概览 [账号] | 事件 [编号] | 认领 事件号 | 申请 事件号 | 待办 | 批准/拒绝 操作号 | 核验/失败 操作号 证据号 | 改进"
    flow = Approvals(store, cfg)
    if op in {"批准", "拒绝", "申请", "核验", "失败"}:
        if not args:
            raise ValueError("id required")
        if op == "申请":
            return "已登记待审批 " + flow.propose(actor, args[0])
        if op in {"核验", "失败"}:
            return flow.reconcile(actor, args[0], op == "核验", args[1])
        return flow.decide(actor, args[0], op == "批准")
    with store.tx() as db:
        if op == "认领":
            item = one(db, "incidents", args[0])
            require(cfg, actor, item["account"], "ops")
            if not can_read(cfg, actor, item):
                raise PermissionError()
            changed = db.execute(
                "UPDATE incidents SET owner=? WHERE id=? AND owner='' AND state='open'",
                (actor, args[0]),
            ).rowcount
            if changed:
                audit(db, actor, args[0], "claimed")
            return "认领成功，尚未批准任何变更" if changed else "无法认领"
        if op == "概览":
            rows = []
            for s in db.execute("SELECT * FROM samples ORDER BY account,source"):
                if args and s["account"] != args[0]:
                    continue
                if not can_read(
                    cfg, actor, {"account": s["account"], "category": "health"}
                ) and not can_read(cfg, actor, {"account": s["account"], "category": "cost"}):
                    continue
                payload = json.loads(s["payload"])
                if payload.pop("security", False) and not can_read(
                    cfg, actor, {"account": s["account"], "category": "security"}
                ):
                    continue
                cost = any(k in payload for k in ("balance", "spent", "traffic"))
                if not can_read(
                    cfg, actor, {"account": s["account"], "category": "cost" if cost else "health"}
                ):
                    continue
                if "traffic" in payload:
                    payload["traffic"] = payload["traffic"]["day"]
                rows.append(
                    f"{s['account']} {s['source']} {s['status']} 最近成功时间 {s['success']} {encode(payload)} 金额单位分"
                )
            return "\n".join(rows)[:3000] or "暂无可见采样"
        if op == "待办":
            rows = []
            for a in db.execute(
                "SELECT * FROM actions WHERE state NOT IN ('done','rejected','cancelled','failed','expired')"
            ):
                try:
                    require(cfg, actor, a["account"], "ops", "finance")
                except PermissionError:
                    continue
                rows.append(
                    action_text(
                        a,
                        financial=can_read(
                            cfg, actor, {"account": a["account"], "category": "cost"}
                        ),
                    )
                )
            return "\n".join(rows)[:3500] or "无待办"
        if op == "改进":
            require(cfg, actor, "*")
            return (
                "\n".join(
                    f"{r['ref']} {r['event']} {r['details']}"
                    for r in db.execute(
                        "SELECT * FROM audit WHERE event LIKE 'rsi_%' ORDER BY seq DESC LIMIT 10"
                    )
                )
                or "暂无改进记录"
            )
        if op != "事件":
            return "请发送 帮助"
        events = (
            [one(db, "incidents", args[0])]
            if args
            else db.execute("SELECT * FROM incidents WHERE state='open' ORDER BY updated DESC")
        )
        return (
            "\n".join(
                f"{i['id']} {i['account']}/{i['env']} {i['resource']} {i['rule']} {i['state']} ×{i['repeats']} {i['detail']} {i['diagnosis']}"
                for i in events
                if can_read(cfg, actor, i)
            )[:3500]
            or "无可见事件"
        )


def receive(store, cfg, payload):
    actor = verify_sender(cfg, payload.get("senderCorpId"), payload.get("senderStaffId"))
    if payload["conversationType"] != "1":
        return "请单聊机器人查询详情和办理审批"
    msg = payload["msgId"]
    if not msg or abs(int(time.time()) - int(payload["createAt"]) // 1000) > 300:
        raise PermissionError()
    with store.tx() as db:
        fresh = db.execute(
            "INSERT OR IGNORE INTO receipts VALUES(?,?)", (msg, int(time.time()))
        ).rowcount
    if not fresh:
        return "该消息已处理，请查询最新状态"
    return command(store, cfg, actor, payload["text"]["content"])


def stream(store, cfg):
    import dingtalk_stream as ding

    class Handler(ding.ChatbotHandler):
        async def process(self, callback):
            try:
                answer = await asyncio.to_thread(receive, store, cfg, callback.data)
            except Exception:
                answer = "请求未通过，请核对身份、权限、编号和当前状态"
            msg = ding.ChatbotMessage.from_dict(callback.data)
            if msg.session_webhook.startswith(
                ("https://oapi.dingtalk.com/", "https://api.dingtalk.com/")
            ):
                async with httpx.AsyncClient(timeout=5) as client:
                    res = await client.post(
                        msg.session_webhook, json={"msgtype": "text", "text": {"content": answer}}
                    )
                    res.raise_for_status()
            return ding.AckMessage.STATUS_OK, "OK"

    client = ding.DingTalkStreamClient(
        ding.Credential(env("DING_CLIENT_ID"), env("DING_CLIENT_SECRET"))
    )
    client.register_callback_handler(ding.ChatbotMessage.TOPIC, Handler())
    client.logger.disabled = True
    return client


def send_direct(ids, text):
    host = "https://api.dingtalk.com/v1.0/"
    token = httpx.post(
        host + "oauth2/accessToken",
        json={"appKey": env("DING_CLIENT_ID"), "appSecret": env("DING_CLIENT_SECRET")},
        timeout=8,
    )
    token.raise_for_status()
    response = httpx.post(
        host + "robot/oToMessages/batchSend",
        headers={"x-acs-dingtalk-access-token": token.json()["accessToken"]},
        json={
            "robotCode": env("DING_ROBOT_CODE"),
            "userIds": ids,
            "msgKey": "sampleText",
            "msgParam": encode({"content": text}),
        },
        timeout=8,
    )
    response.raise_for_status()
    body = response.json()
    if (
        not body.get("processQueryKey")
        or body.get("invalidStaffIdList")
        or body.get("flowControlledStaffIdList")
    ):
        raise ValueError("not delivered")


def message(db, cfg, n):
    if n["category"] == "action":
        a = one(db, "actions", n["ref"])
        if a["state"] != n["kind"]:
            return [], None
        allowed = {"admin", "finance" if n["kind"] == "finance" else "ops"}
        ids = [
            uid
            for uid, u in cfg["users"].items()
            if u["role"] in allowed and (u["role"] == "admin" or a["account"] in u["accounts"])
        ]
        if n["kind"] == "expired":
            ids = [u for u in ids if cfg["users"][u]["role"] == "admin"]
        # One message may have mixed recipients. A private to-do query shows the authorized quote.
        financial = all(
            can_read(cfg, uid, {"account": a["account"], "category": "cost"}) for uid in ids
        )
        return ids, action_text(a, financial=financial)
    i = one(db, "incidents", n["ref"])
    if i["state"] != n["kind"]:
        return [], None
    ids = [
        uid
        for uid, user in cfg["users"].items()
        if user["role"] != "viewer" and can_read(cfg, uid, i)
    ]
    return (
        ids,
        f"{i['id']} · {i['account']} {i['env']} {i['resource']} {i['rule']} {n['kind']} {i['detail']}\n{i['diagnosis']}",
    )


def deliver(store, cfg, send=send_direct):
    now = int(time.time())
    with store.tx() as db:
        due = db.execute(
            "SELECT * FROM notices WHERE sent=0 AND next_try<=? ORDER BY id LIMIT 20", (now,)
        ).fetchall()
    for n in due:
        try:
            with store.tx() as db:
                ids, text = message(db, cfg, n)
            if text is not None and not ids:
                raise ValueError("no recipient")
            if text is not None:
                send(ids, text)
        except Exception:
            with store.tx() as db:
                db.execute(
                    "UPDATE notices SET attempts=attempts+1,next_try=? WHERE id=?",
                    (now + min(3600, 30 * 2 ** min(n["attempts"], 7)), n["id"]),
                )
                audit(db, "ding", n["ref"], "delivery_failed")
        else:
            with store.tx() as db:
                db.execute("UPDATE notices SET sent=1 WHERE id=?", (n["id"],))
