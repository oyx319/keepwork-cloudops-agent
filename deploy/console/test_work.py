import asyncio
import json
from copy import deepcopy

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from cloudops.store import Store

from . import work
from .test_access import as_admin

CASE = {
    "id": "b" * 32,
    "warnings": [{"kind": "到期", "level": 3, "title": "还有 2 天"}],
    "expire": "2030-01-01",
    "ref": "private-ref",
    "name": "private-label",
}


def make_case():
    return {"accounts": {"xiong1": {"enabled": True, "paused": False, "assets": [deepcopy(CASE)]}}}


def test_local_followup(tmp_path, monkeypatch):
    app = FastAPI()
    app.middleware("http")(as_admin)
    store = app.state.store = Store(tmp_path / "work.db")
    work.setup(store)
    work.attach(app)
    data = work.decorate(make_case())

    async def snapshot():
        return data

    monkeypatch.setattr(work, "costs", snapshot)

    async def run():
        asset = data["accounts"]["xiong1"]["assets"][0]
        path = "/console/work/" + asset["id"] + "/"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as c:
            assert (await c.get("/console/work")).status_code == 403
            c.headers["X-CloudOps"] = "local"
            item = {"version": 0, "signal": asset["signal"]}
            assert (await c.post(path + "review", json=item)).status_code == 409
            assert (await c.post(path + "track", json=item)).status_code == 200
            assert (await c.post(path + "track", json=item)).status_code == 409
            assert (await c.post(path + "submit", json=dict(item, version=1))).status_code == 200
            assert (await c.post(path + "review", json=dict(item, version=2))).status_code == 200
            assert (await c.post(path + "execute", json=item)).status_code == 404
            assert (
                await c.post(path + "track", json=dict(item, version=3, command="unsafe"))
            ).status_code == 400
            asset["expire"] = "2031-01-01"
            assert (await c.post(path + "track", json=dict(item, version=3))).status_code == 409
            data["accounts"]["xiong1"]["paused"] = True
            assert (
                await c.post(
                    path + "track", json=dict(item, version=3, signal=work.fingerprint(asset))
                )
            ).status_code == 409
            assert (await c.get("/console/work")).json()["cases"][asset["id"]][
                "state"
            ] == "reviewed"

    asyncio.run(run())
    result = work.snapshot(Store(tmp_path / "work.db"))
    assert len(result["history"]) == 3 and "private-" not in json.dumps(result)
    with store.tx() as db:
        for table in ("actions", "incidents", "notices"):
            assert db.execute(f"select count(*) from {table}").fetchone()[0] == 0


def test_ignore_countdown_but_expiry_changes():
    a = deepcopy(CASE)
    sig = work.fingerprint(a)
    a["warnings"][0]["title"] = "还有 1 天"
    assert work.fingerprint(a) == sig
    a["warnings"][0]["level"] = 2
    assert work.fingerprint(a) != sig
    with pytest.raises(HTTPException):
        work.lookup(make_case(), "a" * 32)
