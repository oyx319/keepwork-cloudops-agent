"""Exercise the same API as the PC console, with temporary storage and offline readers."""

import asyncio
import json
import os
import stat

import httpx
import pytest
from fastapi import FastAPI

from . import accounts


@pytest.fixture
def console(tmp_path, monkeypatch):
    calls = []

    def read(keys, region, kind, day):
        calls.append((region, kind))
        if keys[1] == "dummy-denied" and kind == "bill":
            raise PermissionError("denied " + str(keys))
        if keys[1] == "dummy-waiting" and kind == "bill":
            raise accounts.NotReady
        return 0

    for name in accounts.READERS:
        monkeypatch.setitem(accounts.READERS, name, read)
    app = FastAPI()
    accounts.attach(app)
    fleet = app.state.fleet = accounts.Fleet(tmp_path, tmp_path / "prefs.json")
    app.state.costs = accounts.CostBook(fleet, tmp_path / "costs")
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost/console/accounts/",
        headers={"X-CloudOps": "local"},
    )
    return fleet, client, calls


def profile(account):
    return {
        "revision": account.revision,
        "region": account.region,
        "scopes": ["balance", "bill"],
        "confirmed": True,
        "ak": "dummy-id-" + account.name,
        "sk": "dummy-value-" + account.name,
    }


@pytest.mark.parametrize("name", list(accounts.READERS))
def test_round_trip(console, name, caplog):
    fleet, client, calls = console
    path = fleet.identity_path(fleet.accounts[name])

    async def run():
        async with client:
            body = profile(fleet.accounts[name])
            res = await client.post(name + "/connect", json=body)
            assert res.json() == {"ok": True}
            assert calls == [(body["region"], s) for s in body["scopes"]]
            if os.name != "nt":
                assert stat.S_IMODE(path.stat().st_mode) == 0o600
                assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
            public = await client.get("http://localhost/console/accounts")
            assert public.status_code == 200
            assert "dummy" not in public.text and "profile_id" not in public.text
            current = fleet.accounts[name]
            assert current.source == "file" and current.status["balance"]["value"] == 0
            assert (await client.post(name + "/pause", json={})).is_success
            assert "dummy" not in fleet.state.read_text()
            assert accounts.Fleet(fleet.base, fleet.state).accounts[name].paused
            assert (await client.post(name + "/connect", json=body)).status_code == 409
            rotate = profile(current) | {"sk": "dummy-rotated", "scopes": ["balance"]}
            assert (await client.post(name + "/connect", json=rotate)).is_success
            loaded = accounts.Fleet(fleet.base, fleet.state).accounts[name]
            assert (
                loaded.keys[1] == "dummy-rotated"
                and not loaded.paused
                and loaded.scopes == ["balance"]
            )
            assert "dummy-value" not in path.read_text()
            assert (
                await client.post(
                    name + "/forget", json={"revision": loaded.revision, "confirmed": True}
                )
            ).status_code == 409
            revision = fleet.accounts[name].revision
            assert (
                await client.post(name + "/forget", json={"revision": revision})
            ).status_code == 400
            assert path.exists()
            assert (
                await client.post(name + "/forget", json={"revision": revision, "confirmed": True})
            ).is_success
            assert not path.exists() and fleet.accounts[name].public()["results"] == {}
            assert not accounts.Fleet(fleet.base, fleet.state).accounts[name].keys
            assert "dummy" not in caplog.text

    asyncio.run(run())


def test_reject_invalid_or_reused_before_any_query(console):
    fleet, client, calls = console

    async def run():
        async with client:
            data = profile(fleet.accounts["xiong1"])
            for invalid in (
                {"confirmed": False},
                {"scopes": ["write"]},
                {"sk": None},
                {"region": "https://other.invalid"},
                {"endpoint": "https://other.invalid"},
                {"sk": "x" * 2100},
            ):
                result = await client.post("xiong1/connect", json=data | invalid)
                assert result.status_code == 400 and "dummy" not in result.text
            assert (
                await client.post("xiong1/connect", json=data, headers={"X-CloudOps": "external"})
            ).status_code == 403
            assert (await client.post("xiong1/save", json=data)).status_code == 400
            assert (await client.post("unknown/connect", json=data)).status_code == 404
            assert not calls
            assert (await client.post("xiong1/connect", json=data)).is_success
            duplicate = profile(fleet.accounts["xiong2"]) | {"ak": data["ak"]}
            assert (await client.post("xiong2/connect", json=duplicate)).status_code == 412
            assert len(calls) == 2

    asyncio.run(run())


def test_failed_replacement_is_atomic(console, monkeypatch, caplog):
    fleet, client, calls = console

    async def run():
        async with client:
            assert (
                await client.post("volc/connect", json=profile(fleet.accounts["volc"]))
            ).is_success
            old = fleet.accounts["volc"]
            path = fleet.identity_path(old)
            prior = path.read_bytes()
            for patch in ({"sk": "dummy-denied"}, {"sk": "dummy-waiting", "scopes": ["bill"]}):
                res = await client.post("volc/connect", json=profile(old) | patch)
                assert res.status_code == 422 and "dummy" not in res.text + caplog.text

            def fail(*args):
                raise OSError("private disk")

            monkeypatch.setattr(accounts.os, "replace", fail)
            res = await client.post("volc/connect", json=profile(old) | {"sk": "dummy-rotated"})
            assert res.status_code == 507 and "private disk" not in res.text
            assert path.read_bytes() == prior
            assert set(x.name for x in path.parent.iterdir()) == {path.name, ".initialized.vault"}
            assert fleet.accounts["volc"] is old and not old.paused and not fleet.pending

    asyncio.run(run())


def test_only_one_pending_write(console, monkeypatch):
    fleet, client, calls = console

    async def run():
        start = asyncio.Event()
        release = asyncio.Event()

        async def hold(self, version):
            start.set()
            await release.wait()
            raise TimeoutError

        monkeypatch.setattr(accounts.Account, "collect", hold)
        async with client:
            data = profile(fleet.accounts["xiong1"])
            task = asyncio.create_task(client.post("xiong1/connect", json=data))
            await asyncio.wait_for(start.wait(), 3)
            try:
                assert (await client.post("xiong1/connect", json=data)).status_code == 423
                other = profile(fleet.accounts["xiong2"]) | {"ak": data["ak"]}
                assert (await client.post("xiong2/connect", json=other)).status_code == 412
            finally:
                release.set()
            assert (await task).status_code == 408
            assert not fleet.pending and not fleet.accounts["xiong1"].keys

    asyncio.run(run())


def test_legacy_profile_no_stale_preferences(tmp_path):
    prefs = tmp_path / "prefs.json"
    body = profile(accounts.Account("xiong1"))
    body.pop("revision")
    accounts.store_identity(tmp_path / "identities" / "xiong1.json", body)
    prefs.write_text(
        json.dumps({"xiong1": {"region": "ap-beijing", "scopes": ["balance"], "paused": True}})
    )
    acc = accounts.Fleet(tmp_path, prefs).accounts["xiong1"]
    assert acc.region == "ap-beijing" and acc.paused and acc.scopes == ["balance"]


def test_misplaced_credentials_never_become_billing_history(tmp_path):
    path = tmp_path / "archive.json"
    entry = {"amount": 120, "parts": {"storage": 120}}
    path.write_text(json.dumps({"volc": {"2026-01": entry}}))
    assert accounts.read_archive(path)["volc"]["2026-01"] == entry
    for misplaced in (
        {"volc": profile(accounts.Account("volc"))},
        {"volc": {"2026-01": entry | {"sk": "dummy-value"}}},
    ):
        path.write_text(json.dumps(misplaced))
        fleet = accounts.Fleet(tmp_path, tmp_path / "prefs.json")
        assert fleet.archive == {} and fleet.import_error


def test_stale_request_cannot_remove_replacement(console):
    fleet, client, _ = console

    async def run():
        async with client:
            assert (
                await client.post("volc/connect", json=profile(fleet.accounts["volc"]))
            ).is_success
            old = fleet.accounts["volc"]
            payload = json.dumps({"revision": old.revision, "confirmed": True}).encode()

            async def delayed_body():
                replacement = profile(old) | {"sk": "dummy-replacement"}
                assert (await client.post("volc/connect", json=replacement)).is_success
                yield payload

            result = await client.post(
                "volc/forget",
                content=delayed_body(),
                headers={"content-type": "application/json", "content-length": str(len(payload))},
            )
            assert result.status_code == 409
            assert (
                accounts.Fleet(fleet.base, fleet.state).accounts["volc"].keys[1]
                == "dummy-replacement"
            )

    asyncio.run(run())
