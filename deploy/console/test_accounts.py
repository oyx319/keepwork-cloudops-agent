"""Local regression tests with fake credentials. No external requests."""

import asyncio
import json
from datetime import date

import pytest

from . import accounts, readers


def sample():
    return dict(
        ak="dummy-acct",
        sk="dummy-secret",
        region="ap-guangzhou",
        scopes=["balance", "bill"],
        confirmed=True,
    )


def test_configuration_and_storage(tmp_path):
    (tmp_path / "identities").mkdir()
    (tmp_path / "identities/xiong1.json").write_text(json.dumps(sample()))
    state = tmp_path / "prefs.json"
    fleet = accounts.Fleet(tmp_path, state)
    a = fleet.accounts["xiong1"]
    a.stop()
    fleet.persist(a)
    assert accounts.Fleet(tmp_path, state).accounts["xiong1"].paused
    assert "dummy" not in state.read_text() + json.dumps(a.public())


@pytest.mark.parametrize(
    "patch",
    [
        dict(region="unlisted"),
        dict(scopes=["write"]),
        dict(scopes=[]),
        dict(endpoint="other"),
        dict(confirmed=False),
    ],
)
def test_whitelist(patch):
    with pytest.raises(ValueError):
        accounts.validate("xiong1", sample() | patch, False)


def test_no_leak_and_partial_success(monkeypatch):
    a = accounts.Account("xiong1")
    a.configure(sample())

    def read(*args):
        if args[2] == "balance":
            return 234
        raise ValueError("dummy-secret")

    monkeypatch.setitem(readers.READERS, a.name, read)
    asyncio.run(a.collect(a.version))
    assert "dummy" not in json.dumps(a.public())
    assert a.status["balance"]["value"] == 234
    assert "error" in a.status["bill"]
    monkeypatch.setitem(readers.READERS, a.name, lambda *args: 1 / 0)
    asyncio.run(a.collect(a.version))
    assert a.status["balance"]["value"] == 234 and a.status["balance"]["error"]
    a.configure({"region": a.region, "scopes": ["bill"]})
    assert "balance" not in a.status


def test_retry_transient_only(monkeypatch):
    a = accounts.Account("volc")
    a.configure(sample() | dict(region="cn-beijing"))
    called = []

    async def nothing(_):
        pass

    def read(*args):
        called.append(args[2])
        if len(called) == 1:
            raise TimeoutError()
        if args[2] == "bill":
            raise PermissionError("permission denied")
        return 12

    monkeypatch.setattr(asyncio, "sleep", nothing)
    monkeypatch.setitem(readers.READERS, a.name, read)
    asyncio.run(a.collect(a.version))
    assert called == ["balance", "balance", "bill"]
    assert a.status["balance"]["value"] == 12 and a.status["bill"]["error"] == "缺少此项读取权限"


def test_qiniu_last_settlement(monkeypatch):
    a = accounts.Account("qiniu")
    a.configure(sample() | dict(region="global", scopes=["bill"]))
    calls = []

    def read(*args):
        calls.append(args[-1])
        if len(calls) == 1:
            raise readers.NotReady
        return 150

    monkeypatch.setitem(readers.READERS, a.name, read)
    asyncio.run(a.collect(a.version))
    assert a.status["bill"]["pending"]
    assert a.status["bill"]["period"] != calls[0].strftime("%Y-%m")


def test_qiniu_precision(monkeypatch):
    class Reply:
        def json(self):
            return {"data": {"total_money": 1345000000, "list": [{}]}}

        def raise_for_status(self):
            pass

    monkeypatch.setattr(readers.httpx, "get", lambda *a, **k: Reply())
    assert (
        readers.qiniu_read(("dummy-key", "dummy-secret"), "global", "bill", date(2026, 1, 3))
        == 1345
    )


def test_no_resource_identifiers():
    assert readers.summary([("RUNNING", "2028-01-03T12:00:00"), ("Stopped", None)]) == {
        "running": 1,
        "total": 2,
        "expires": ["2028-01-03"],
    }
