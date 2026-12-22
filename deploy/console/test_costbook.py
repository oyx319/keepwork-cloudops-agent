import asyncio
import json
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

from cloudops.agents.engine import CST

from . import bills, costbook
from .accounts import Fleet
from .readers import NotReady


@pytest.fixture
def book(tmp_path):
    fleet = Fleet(tmp_path, tmp_path / "prefs.json")
    a = fleet.accounts["xiong1"]
    a.configure(
        dict(
            ak="dummy-key",
            sk="dummy-secret",
            region="ap-guangzhou",
            scopes=["bill"],
            confirmed=True,
        )
    )
    return costbook.CostBook(fleet, tmp_path / "costs")


def test_rollover():
    assert bills.periods(date(2026, 1, 8)) == [
        "2025-07",
        "2025-08",
        "2025-09",
        "2025-10",
        "2025-11",
        "2025-12",
        "2026-01",
    ]


def test_time_only_rollover_refreshes_and_keeps_old_evidence(book):
    now = datetime(2026, 12, 31, 23, 59, 55, tzinfo=CST)
    assert book.progress(now)["as_of"] != book.progress(now + timedelta(seconds=5))["as_of"]
    months = bills.periods(now.date())
    at = int(now.timestamp()) - 8000
    old = {m: {"at": at, "total": 0} for m in months}
    snapshot = costbook.dated_history(old, months, now)
    assert snapshot[months[-1]]["stale"] is True and snapshot[months[-1]]["total"] == 0
    assert snapshot[months[-2]]["stale"] is False
    assert "stale" not in old[months[-1]]


def test_reconcile():
    rows = [
        ("CVM", "a", "资源", Decimal("1.006"), "test"),
        ("CVM", "b", "资源", Decimal("1.006"), "test"),
        ("CVM", "a", "资源", Decimal("-0.5"), ""),
    ]
    bill = bills.reconcile(151, rows)
    assert bill["lines"][0][3:] == [51, "test"]
    assert bill["gap"] == -1 and sum(x[3] for x in bill["lines"]) == 151
    assert bill["lines"][-1][0] == "分位舍入"
    with pytest.raises(NotReady):
        bills.reconcile(0, [])


def test_split_accounting(book, monkeypatch):
    def get(keys, path):
        if "separate" in path:
            return {
                "list": [
                    dict(
                        product="CDN",
                        item="bandwidth",
                        resource_name="one.example",
                        resource_type="domain",
                        resource_money=200000000,
                    )
                ]
            }
        return {
            "total_money": 250000000,
            "list": [
                dict(product="CDN", item="bandwidth", item_money=200000000),
                dict(product="storage", item="size", item_money=50000000),
            ],
        }

    monkeypatch.setattr(bills, "qiniu_get", get)
    result = bills.reconcile(
        *bills.qiniu_rows(book.fleet.accounts["qiniu"], "2026-06", date(2026, 6, 30), True)
    )
    assert result["total"] == 250 and result["gap"] == 0
    assert [x[2] for x in result["lines"]] == ["域名", "计费项"]


def test_same_item_two_zones(book, monkeypatch):
    def get(keys, path):
        if "separate" in path:
            return {
                "list": [dict(product="P", item="I", resource_name="r", resource_money=100000000)]
            }
        return {
            "total_money": 200000000,
            "list": [dict(product="P", item="I", item_money=100000000, zone=z) for z in ("A", "B")],
        }

    monkeypatch.setattr(bills, "qiniu_get", get)
    result = bills.reconcile(
        *bills.qiniu_rows(book.fleet.accounts["qiniu"], "2026-06", date(2026, 6, 30), True)
    )
    assert [r[5]["region"] for r in result["lines"]] == ["A", "B"]
    assert all(r[2] == "计费项" for r in result["lines"])
    assert not result["gap"]


def test_scope_and_retention(book, monkeypatch):
    from . import tencent_inventory

    monkeypatch.setattr(
        tencent_inventory,
        "inventory",
        lambda *args: {
            "period": bills.periods()[-1],
            "at": int(costbook.time.time()),
            "regions": [],
            "sources": {},
            "failures": {},
        },
    )

    async def instant(_):
        return

    monkeypatch.setattr(asyncio, "sleep", instant)
    monkeypatch.setattr(
        costbook,
        "collect_month",
        lambda *args: {"total": 120, "lines": [], "at": int(costbook.time.time())},
    )
    asyncio.run(book.cycle())
    public = book.snapshot()
    assert len(public["accounts"]["xiong1"]["history"]) == 7
    assert all(not a["history"] for k, a in public["accounts"].items() if k != "xiong1")
    assert "dummy" not in json.dumps(public)

    def fail(*args):
        raise RuntimeError("dummy-secret")

    monkeypatch.setattr(costbook, "collect_month", fail)
    book.force = True
    asyncio.run(book.cycle())
    public = book.snapshot()
    assert all(
        "error" in x and x["total"] == 120 for x in public["accounts"]["xiong1"]["history"].values()
    )
    assert "dummy" not in json.dumps(public)
    book.fleet.accounts["xiong1"].keys = ("rotated-key", "rotated-secret")
    assert not book.snapshot()["accounts"]["xiong1"]["history"]


def budget():
    return dict(
        rev=0,
        limits=dict(company=12345, xiong1=1111, xiong2=2222, volc=None, qiniu=999),
        month="default",
        warning=80,
    )


def test_budget_persistence_and_concurrency(book):
    body = budget()
    book.save_budget(body)
    month = bills.periods()[-1]
    with pytest.raises(HTTPException) as conflict:
        book.save_budget(body)
    assert conflict.value.status_code == 409
    book.save_budget(body | {"rev": 1, "month": month, "limits": body["limits"] | {"volc": 110}})
    second = costbook.CostBook(book.fleet, book.root)
    assert second.budgets["plans"][month]["limits"]["volc"] == 110
    assert second.budgets["plans"]["default"]["limits"] == body["limits"]
    second.save_budget(body | {"rev": 2, "month": month, "limits": dict.fromkeys(body["limits"])})
    assert month not in second.budgets["plans"]


@pytest.mark.parametrize("value", [True, -1, 0, 1.2, "100", 10**14])
def test_limits(book, value):
    b = budget()
    b["limits"]["company"] = value
    with pytest.raises(ValueError):
        book.save_budget(b)


def test_budget_routes(book):
    asyncio.run(check_budget_routes(book))


async def check_budget_routes(book):
    import httpx
    from fastapi import FastAPI

    server = FastAPI()
    server.state.costs = book
    costbook.routes(server)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server), base_url="http://localhost"
    ) as client:
        path = "/console/costs/budget"
        assert (await client.post(path, json=budget())).status_code == 403
        client.headers["X-CloudOps"] = "local"
        assert (await client.post(path, json=budget())).status_code == 200
        assert (await client.post(path, json=budget())).status_code == 409
        server.state.costs = costbook.CostBook(book.fleet, book.root)
        result = (await client.get("/console/costs")).json()
        assert result["budgets"]["plans"]["default"]["limits"] == budget()["limits"]
        assert "dummy" not in json.dumps(result)
        assert (await client.post("/console/costs/other", json={})).status_code == 404
