"""No network required. Verify the combined view does not double-charge or hide gaps."""

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from cloudops.agents.engine import CST

from . import tencent_inventory as tx
from .bills import periods, reconcile
from .governance import identify

NOW = datetime(2026, 12, 22, 13, tzinfo=CST)
MONTHS = periods(NOW.date())


def report(sources, history=None, failures=None):
    return identify(
        history or {},
        dict(period=MONTHS[-1], sources=sources, failures=failures or {}),
        MONTHS,
        NOW,
    )


def record(source="续费", **kwargs):
    return dict(code="p_cvm", ref="r", region="ap-beijing", source=source, product="CVM") | kwargs


def test_join_regions_and_precision():
    rows = [
        ("CVM", "r", "资源", Decimal(amt), "", dict(code=code, region=zone))
        for code, zone, amt in [
            ("p_cvm", "华北地区（北京）", "80"),
            ("p_cvm", "华南地区（广州）", "-1"),
            ("billVirtualId", "其他", "-0.02"),
        ]
    ]
    result = report(
        {
            "续费": [record(expire="2026-12-23 00:00:00", renew="NOTIFY_AND_MANUAL_RENEW")],
            "消耗": [record("消耗", used=257)],
            "CVM ap-beijing": [record("CVM", state="RUNNING")],
        },
        {"2026-11": reconcile(7899, rows)},
    )
    assert len(result["assets"]) == 2
    bj, gz = result["assets"]
    assert bj["level"] == 3 and bj["state"] == "RUNNING" and bj["days"] == 1
    assert bj["bills"]["2026-11"] == 8000 and bj["used"] == 257
    assert gz["bills"]["2026-11"] == -100 and gz["evidence"] == "历史账单"
    assert result["adjustments"] == {"2026-11": -1}


def test_lifecycle_utc_and_associated_disk():
    t = "2026-12-22T17:00:00Z"
    rows = report(
        {
            "CVM ap-beijing": [record("CVM", renew="NOTIFY_AND_AUTO_RENEW", expire=t)],
            "CBS ap-beijing": [record("CBS", code="p_cbs", ref="d", parent="r", expire=t)],
            "快照 ap-beijing": [record("快照", code="p_snapshot", ref="s", expire=t)],
        }
    )["assets"]
    assert [r["days"] for r in rows] == [1, 1, 1]
    assert [r["level"] for r in rows] == [2, 1, 1]
    assert [r["warnings"][0]["kind"] for r in rows] == ["到期", "关联", "备份"]


def test_dynamic_cost_and_new_product_without_inventory():
    bill = reconcile(
        20000,
        [("任意新产品", "group", "资源", Decimal(200), "", dict(code="p_added", region="ap-new"))],
    )
    a = report({}, {"2026-10": {"total": 0}, "2026-11": bill})["assets"][0]
    assert a["direct"] and a["region"] == "ap-new" and a["level"] == 2
    assert {w["kind"] for w in a["warnings"]} == {"费用", "核验"}
    a = report({}, {"2026-11": bill})["assets"][0]
    assert all(w["kind"] != "费用" for w in a["warnings"])


@pytest.mark.parametrize("provider", ["volc", "qiniu"])
def test_finance_only_is_not_running_or_idle(provider):
    bill = reconcile(20000, [("计量服务", "g", "计费项", Decimal(200), "")])
    history = {MONTHS[-3]: {"total": 0}, MONTHS[-2]: bill}
    a = identify(history, {}, MONTHS, NOW, provider)["assets"][0]
    assert a["direct"] and a["coverage"] == "finance"
    assert {w["kind"] for w in a["warnings"]} == {"核验", "费用"}
    assert not a.get("state") and "days" not in a
    bill["stale"] = True
    a = identify(history, {}, MONTHS, NOW, provider)["assets"][0]
    assert a["stale"] and {w["kind"] for w in a["warnings"]} == {"核验"}


@pytest.mark.parametrize("points,category", [(134, "核验"), (168, "优化")])
def test_sample_coverage(monkeypatch, points, category):
    def sample(keys, action, params, region):
        assert action == "GetMonitorData" and params["Period"] == 3600
        return {
            "DataPoints": [
                dict(Dimensions=[dict(Name="InstanceId", Value="r")], Values=[2] * points + [None])
            ]
        }

    monkeypatch.setattr(tx, "read", sample)
    data = tx.cpu(None, "ap-beijing", ["r"])
    asset = record("CVM", cpu=data.get("r"), state="RUNNING")
    a = report({"CVM ap-beijing": [asset]})["assets"][0]
    assert a["warnings"][0]["kind"] == category


def test_partial_queries_and_read_scope(monkeypatch):
    account = SimpleNamespace(name="xiong1", keys=("dummy",), scopes=["bill"], paused=False)
    seen = []

    def read(keys, action, params, region=""):
        seen.append((action, region))
        if action == "DescribeRenewInstances":
            return dict(InstanceList=[])
        if action == "DescribeCostSummaryByResource":
            return dict(Data=[], RecordNum=0)
        if action == "DescribeRegions":
            return dict(RegionSet=[{"Region": "ap-beijing"}, {"Region": "ap-guangzhou"}])
        if action == "DescribeInstances":
            return dict(InstanceSet=[], TotalCount=0)
        if action == "DescribeDisks" and region == "ap-beijing":
            return dict(DiskSet=[], TotalCount=0)
        raise ValueError()

    monkeypatch.setattr(tx, "read", read)
    tx.inventory(account)
    assert {x[0] for x in seen} == {"DescribeRenewInstances", "DescribeCostSummaryByResource"}
    account.scopes.append("instances")
    inv = tx.inventory(account)
    assert set(inv["failures"]) == {"资源中心", "CBS ap-guangzhou"}
    assert "CVM ap-guangzhou" in inv["sources"] and "CBS ap-beijing" in inv["sources"]
    account.paused = True
    with pytest.raises(ValueError):
        tx.inventory(account)
    assert all(k.startswith(("Describe", "Search", "Get")) for k in tx.ACTIONS)


def test_tokens_and_total(monkeypatch):
    monkeypatch.setattr(tx, "read", lambda *args: dict(rows=[1], NextToken="same"))
    with pytest.raises(ValueError):
        tx.by_token(None, "SearchResources", "rows")
    monkeypatch.setattr(tx, "read", lambda *args: dict(rows=[], TotalCount=1))
    with pytest.raises(ValueError):
        tx.by_offset(None, "DescribeInstances", "rows")


def test_stale_rows_have_warnings_and_blank_no_longer_paid():
    x = record("CBS", code="p_cbs", state="UNATTACHED")
    a = report({"CBS ap-beijing": [x]}, failures={"CBS ap-beijing": "上次快照"})["assets"][0]
    assert a["stale"] and {w["kind"] for w in a["warnings"]} == {"核验", "优化"}
    assert not a["direct"]
