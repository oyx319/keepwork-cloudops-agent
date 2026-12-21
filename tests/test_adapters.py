import json
from datetime import date
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import httpx
import pytest

from cloudops.agents.engine import ingest
from cloudops.app import cycle
from cloudops.integrations import ding, execute
from cloudops.providers import loader, qiniu_cloud, tencent, volc

DAY = date(2026, 12, 21)


@pytest.fixture
def keys(cfg, monkeypatch):
    for info in cfg["accounts"].values():
        for key in ("ak", "sk"):
            monkeypatch.setenv(info[key], "fixture")
    return cfg["accounts"]


def test_tx(keys, monkeypatch):
    client = Mock()
    client.DescribeAccountBalance.return_value = Obj(RealBalance=1122)
    client.DescribeBillSummaryByPayMode.return_value = Obj(
        SummaryOverview=[Obj(RealTotalCost="2.95")]
    )
    client.DescribeInstances.return_value = Obj(
        InstanceSet=[Obj(InstanceId="node", ExpiredTime="2030-01-01")], TotalCount=1
    )
    monkeypatch.setattr(tencent.billing_client, "BillingClient", Mock(return_value=client))
    monkeypatch.setattr(tencent.cvm_client, "CvmClient", Mock(return_value=client))
    assert tencent.read(keys["xiong1"], "bill", DAY) == {"spent": 295, "period": "2026-12"}
    assert tencent.read(keys["xiong2"], "balance", DAY) == {"balance": 1122}
    assert tencent.read(keys["xiong2"], "instances", DAY)["assets"][0]["resource"] == "node"


def test_volc(keys, monkeypatch):
    client = Mock()
    client.query_balance_acct.return_value = Obj(available_balance="22.76")
    client.list_bill_overview_by_prod.side_effect = [
        Obj(list=[Obj(payable_amount="12.01")], next_token="next"),
        Obj(list=[Obj(payable_amount="30")], next_token=None),
    ]
    client.describe_instances.return_value = Obj(
        instances=[Obj(instance_id="test", expired_at="2030-01-01")], next_token=None
    )
    monkeypatch.setattr(volc.bill, "BILLINGApi", Mock(return_value=client))
    monkeypatch.setattr(volc.ecs, "ECSApi", Mock(return_value=client))
    assert volc.read(keys["volc"], "balance", DAY) == {"balance": 2276}
    assert volc.read(keys["volc"], "bill", DAY) == {"spent": 4201, "period": "2026-12"}
    assert volc.read(keys["volc"], "instances", DAY)["assets"][0]["resource"] == "test"
    with pytest.raises(ValueError):
        list(volc.pages(lambda x: Obj(items=[1], next_token="same"), "items"))


def test_qiniu_api(keys, monkeypatch):
    reply = Mock()
    reply.json.side_effect = [
        {"data": {"cash_balance": 150000000}},
        {"data": {"items": [{"fee": 80000000}]}},
    ]
    get = Mock(return_value=reply)
    monkeypatch.setattr(httpx, "get", get)
    assert qiniu_cloud.read(keys["qiniu"], "balance", DAY)["balance"] == 150
    assert qiniu_cloud.read(keys["qiniu"], "bill", DAY)["spent"] == 80
    assert get.call_args.kwargs["headers"]["Authorization"].startswith("Qiniu ")
    assert "start=2026-12-01" in get.call_args.args[0]
    monkeypatch.setattr(
        qiniu_cloud.qiniu.CdnManager,
        "get_flux_data",
        Mock(return_value=({"data": {"example": {}}}, Obj(status_code=200))),
    )
    assert qiniu_cloud.read(keys["qiniu"], "traffic", DAY)["traffic"]["day"] == "2026-12-20"


def test_prom_and_feeds(cfg, monkeypatch, tmp_path):
    now = 10000
    info = cfg["accounts"]["volc"]
    spec = {
        "type": "prometheus",
        "resource": "db",
        "url": "https://metrics.invalid",
        "query": "cpu",
        "rule": "cpu",
        "threshold": 75,
    }
    monkeypatch.setattr(
        loader,
        "get_json",
        Mock(return_value={"status": "success", "data": {"result": [{"value": [now, "81"]}]}}),
    )
    assert loader.load("volc", info, spec, now)["signals"][0]["bad"]
    with pytest.raises(ValueError):
        loader.load("volc", info, spec, now + 1000)
    spec = {"type": "feed", "file": str(tmp_path / "obs.json")}
    data = {"balance": 99}
    (tmp_path / "obs.json").write_text(
        json.dumps({"account": "volc", "env": "prod", "at": now, "data": data})
    )
    assert loader.load("volc", info, spec, now) == data
    with pytest.raises(ValueError):
        loader.load("qiniu", info, spec, now)


def test_existing_queue(cfg, monkeypatch):
    cfg.update(
        live_actions=True,
        bridge={"url": "https://bridge.invalid", "token": "TEST_BRIDGE", "enqueue_verified": True},
    )
    monkeypatch.setenv("TEST_BRIDGE", "fake")

    def reply(body):
        return httpx.Response(
            200, json=body, request=httpx.Request("GET", "https://bridge.invalid")
        )

    get = Mock(
        side_effect=[reply({"items": [{"id": "abc", "status": "firing"}]}), reply({"items": []})]
    )
    monkeypatch.setattr(httpx, "get", get)
    post = Mock(return_value=reply({"status": "queued", "task_id": "queue", "incident_id": "abc"}))
    monkeypatch.setattr(httpx, "post", post)
    data = loader.load(
        "xiong1",
        cfg["accounts"]["xiong1"],
        {"type": "keep", "url": "https://keep.invalid", "token": "TEST_BRIDGE", "ids": ["abc"]},
        0,
    )
    assert data["signals"][0]["bad"]
    assert (
        execute.execute(
            cfg,
            {"id": "job", "account": "xiong1"},
            {"route": "bridge", "env": "prod", "target": {"incident_id": "abc"}},
        )
        == "bridge/task/queue"
    )
    assert post.call_args.kwargs["json"]["force"] is False


def test_ding_transports(monkeypatch, cfg, db):
    for name in ("DING_CLIENT_ID", "DING_CLIENT_SECRET", "DING_ROBOT_CODE"):
        monkeypatch.setenv(name, "test")
    assert ding.stream(db, cfg).callback_handler_map
    auth = Mock()
    auth.json.return_value = {"accessToken": "fixture"}
    res = Mock()
    res.json.return_value = {"processQueryKey": "fixture"}
    post = Mock(side_effect=[auth, res])
    monkeypatch.setattr(httpx, "post", post)
    ding.send_direct(["test"], "offline")
    assert post.call_args.kwargs["json"]["userIds"] == ["test"]


def test_cycle_local(db, cfg, monkeypatch):
    monkeypatch.setattr("cloudops.app.load", lambda *args: {"balance": 10})
    cycle(db, cfg)
    with db.tx() as conn:
        assert conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0] == 4


def test_model(db, cfg, monkeypatch):
    from cloudops.integrations.diagnose import diagnose

    ingest(
        db,
        cfg,
        "qiniu",
        "http",
        {"checks": [{"resource": "private-resource", "bytes": 0, "status": 200}]},
    )
    cfg["model"] = {"name": "local", "url": "https://model.invalid", "token": "TEST_MODEL"}
    monkeypatch.setenv("TEST_MODEL", "test")
    res = Mock()
    res.json.return_value = {"choices": [{"message": {"content": "retest"}}]}
    spy = Mock(return_value=res)
    monkeypatch.setattr(httpx, "post", spy)
    diagnose(db, cfg)
    assert "private-resource" not in str(spy.call_args)
    assert "retest" in ding.command(db, cfg, "example-admin", "事件")
