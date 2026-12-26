import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import Mock

import pytest

from cloudops.integrations.ding import command, deliver, receive
from cloudops.integrations.execute import execute
from cloudops.store import one
from cloudops.workflows.approval import Approvals

OPS = "example-ops"
FIN = "example-finance"
ADMIN = "example-admin"


def test_exactly_once(db, cfg, sample):
    flow = Approvals(db, cfg)
    ref = sample()[0]
    assert not sample()
    assert "×2" in command(db, cfg, OPS, "事件")
    assert "尚未批准" in command(db, cfg, OPS, "认领 " + ref)
    aid = flow.propose(OPS, ref)
    with pytest.raises(sqlite3.IntegrityError):
        flow.propose(OPS, ref)
    with pytest.raises(PermissionError):
        flow.decide(FIN, aid, True)
    send = Mock(return_value="external/task")
    assert flow.dispatch(aid, send) == "ops"
    assert flow.decide(OPS, aid, True) == "ready"
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: flow.dispatch(aid, send), range(4)))
    assert send.call_count == 1
    assert flow.decide(OPS, aid, True) == "submitted"
    with pytest.raises(ValueError):
        flow.reconcile(OPS, aid, True, "premature")
    assert sample(100) == [ref]
    assert flow.reconcile(OPS, aid, True, "rechecked") == "done"
    assert sample()[0] != ref


@pytest.mark.parametrize(
    "single,monthly,company,count",
    [
        (100, 150, 500, 1),
        (100, 500, 150, 1),
        (10, 500, 500, 0),
        (None, 500, 500, 0),
        (100, 200, 200, 2),
    ],
)
def test_budget_atomic(db, cfg, sample, single, monthly, company, count):
    cfg["budget"] = {
        "monthly": company,
        "accounts": {"qiniu": {"single": single, "monthly": monthly}},
    }
    flow = Approvals(db, cfg)
    cfg["allow"]["app.js"].update(once_fen=10, monthly_fen=90)
    cfg["allow"]["b.js"] = deepcopy(cfg["allow"]["app.js"])
    cfg["allow"]["b.js"]["target"]["url"] = "https://edge.example.invalid/b.js"
    cfg["accounts"]["qiniu"]["sources"]["second"] = {
        "type": "http",
        "resource": "b.js",
        "url": "https://edge.example.invalid/b.js",
    }
    ids = [flow.propose(OPS, sample(name=n)[0]) for n in ("app.js", "b.js")]
    with ThreadPoolExecutor(2) as pool:
        decisions = list(pool.map(lambda aid: flow.decide(OPS, aid, True), ids))
    assert decisions.count("ready") == count
    if count < 2:
        aid = ids[decisions.index("finance")]
        with pytest.raises(PermissionError):
            flow.decide(OPS, aid, True)
        assert flow.decide(FIN, aid, True) == "ready"


def test_no_double_admin(db, cfg, sample):
    cfg["allow"]["app.js"]["monthly_fen"] = 500
    flow = Approvals(db, cfg)
    aid = flow.propose(ADMIN, sample()[0])
    assert flow.decide(ADMIN, aid, True) == "finance"
    with pytest.raises(PermissionError):
        flow.decide(ADMIN, aid, True)
    assert flow.decide(FIN, aid, False) == "rejected"


@pytest.mark.parametrize(
    "why,expected",
    [
        ("timeout", "expired"),
        ("plan", "cancelled"),
        ("resolved", "cancelled"),
        ("disabled", "cancelled"),
    ],
)
def test_invalidation(db, cfg, sample, why, expected):
    now = int(time.time())
    flow = Approvals(db, cfg, lambda: now)
    aid = flow.propose(OPS, sample()[0])
    flow.decide(OPS, aid, True)
    if why == "timeout":
        now += 3601
    if why == "plan":
        cfg["allow"]["app.js"]["once_fen"] = 100
    if why == "resolved":
        sample(123)
    flow.maintain()
    assert flow.dispatch(aid, lambda a, p: execute(cfg, a, p)) == expected


def test_crash_and_timeout(db, cfg, sample):
    flow = Approvals(db, cfg)
    aid = flow.propose(OPS, sample()[0])
    flow.decide(OPS, aid, True)
    send = Mock(side_effect=TimeoutError())
    assert flow.dispatch(aid, send) == "unknown"
    assert flow.dispatch(aid, send) == "unknown" and send.call_count == 1
    with db.tx() as conn:
        conn.execute("UPDATE actions SET state='running'")
    flow.maintain(restart=True)
    with db.tx() as conn:
        assert one(conn, "actions", aid)["state"] == "unknown"
    with pytest.raises(PermissionError):
        flow.reconcile(OPS, aid, False, "uncertain")
    assert flow.reconcile(ADMIN, aid, False, "provider confirmed failure") == "failed"


def test_chat_isolation_duplicate_delivery(db, cfg, sample):
    ref = sample()[0]
    sample(acct="xiong1")
    payload = {
        "senderCorpId": cfg["corp"],
        "senderStaffId": "example-viewer",
        "conversationType": "1",
        "createAt": int(time.time() * 1000),
        "msgId": "abc",
        "text": {"content": "事件"},
    }
    msg = receive(db, cfg, payload)
    assert ref in msg and "xiong1" not in msg
    assert "已处理" in receive(db, cfg, payload)
    assert "单聊" in receive(db, cfg, payload | {"conversationType": "2"})
    with pytest.raises(PermissionError):
        receive(db, cfg, payload | {"senderCorpId": "unknown"})
    with pytest.raises(PermissionError):
        command(db, cfg, "example-viewer", "申请 " + ref)
    sender = Mock()
    deliver(db, cfg, sender)
    deliver(db, cfg, sender)
    assert sender.call_count == 2
    assert "example-viewer" not in sender.call_args.args[0]


def test_action_quotes_follow_cost_role_in_inbox_and_mixed_notifications(db, cfg, sample):
    cfg["users"]["example-ops"]["cost"] = True
    cfg["allow"]["app.js"].update(once_fen=12345, monthly_fen=45678)
    aid = Approvals(db, cfg).propose("example-ops", sample()[0])
    ops = command(db, cfg, "example-ops", "待办")
    assert aid in ops and "¥" not in ops and "123.45" not in ops
    for who in ("example-finance", "example-admin"):
        text = command(db, cfg, who, "待办")
        assert "¥123.45" in text and "¥456.78" in text
    sender = Mock()
    deliver(db, cfg, sender)
    ops_messages = [
        text for (ids, text), _ in sender.call_args_list if "example-ops" in ids and aid in text
    ]
    assert ops_messages and all("¥" not in text for text in ops_messages)


def test_delivery_failure(db, cfg, sample):
    sample()
    deliver(db, cfg, Mock(side_effect=TimeoutError))
    with db.tx() as conn:
        assert (
            conn.execute("SELECT count(*) FROM notices WHERE attempts=1 AND sent=0").fetchone()[0]
            == 1
        )


def test_bridge_binding(cfg, monkeypatch):
    target = dict(
        incident_id="abc", namespace="ns", resource="item", service="svc", runbook_id="restart"
    )
    cfg.update(live_actions=True, bridge={"url": "https://bridge.invalid", "token": "FAKE"})
    monkeypatch.setenv("FAKE", "fixture")
    import httpx

    from cloudops.workflows.approval import Precondition

    response = Mock()
    response.json.return_value = {"items": [target | {"status": "pending", "id": "case"}]}
    monkeypatch.setattr(httpx, "get", Mock(return_value=response))
    p = {"route": "bridge", "target": target, "env": "prod"}
    assert execute(cfg, {"account": "xiong2"}, p) == "bridge/pending/case"
    with pytest.raises(Precondition):
        execute(cfg, {"account": "xiong2"}, p | {"target": target | {"namespace": "other"}})


def test_qiniu_guard(cfg, monkeypatch):
    from cloudops.workflows.approval import Precondition

    cfg["live_actions"] = True
    plan = cfg["allow"]["app.js"]
    api = Mock()
    api.refresh_urls.return_value = ({"requestId": "ok"}, Mock(status_code=200))
    monkeypatch.setattr("cloudops.providers.qiniu_cloud.cdn", lambda *a, **kw: api)
    for code, size in [(404, 20), (200, 0), (200, 10)]:
        monkeypatch.setattr(
            "cloudops.integrations.execute.probe",
            Mock(return_value={"status": code, "bytes": size}),
        )
        if code == 200 and size:
            assert execute(cfg, {"account": "qiniu"}, plan) == "ok"
        else:
            with pytest.raises(Precondition):
                execute(cfg, {"account": "qiniu"}, plan)
    api.refresh_urls.assert_called_once_with([plan["target"]["url"]])
