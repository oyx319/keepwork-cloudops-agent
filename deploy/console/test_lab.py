"""Offline protocol and authorization regression controls."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from cloudops.store import Store

from . import advisor, channel, external, lab, streaming, work
from .test_access import as_admin
from .test_links import example, profile


def test_all_protocols_and_custom_preflight_without_network(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("outbound network in offline lab")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)

    async def check():
        result = await lab.check()
        assert result["offline"] and result["total"] == result["passed"] == 36
        custom = profile("chat", "https://api.openai.com/v1/chat/completions")
        with pytest.raises(HTTPException):
            await lab.check(custom)
        custom.pop("id")
        custom.pop("key")
        result = await lab.check(custom)
        assert result["total"] == result["passed"] == 12
        assert result["checks"][0]["endpoint"] == custom["base"]
        with pytest.raises(HTTPException):
            await lab.check({**custom, "protocol": "messages"})
        with pytest.raises(HTTPException):
            await lab.check({**custom, "tokens": True})

    asyncio.run(check())


def test_gates_and_error_handling(tmp_path, monkeypatch):
    app = FastAPI()
    app.middleware("http")(as_admin)
    app.state.advisor = advisor.Advisor(tmp_path)
    app.state.store = Store(tmp_path / "app.db")
    work.setup(app.state.store)
    advisor.attach(app)
    lab.attach(app)

    async def costs():
        return example()

    monkeypatch.setattr(work, "costs", costs)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            assert (await client.post("/console/lab/protocols", json={})).status_code == 403
            client.headers["X-CloudOps"] = "local"
            for body in [[], {"profile": None}, {"url": "invalid"}, {"profile": profile()}]:
                assert (await client.post("/console/lab/protocols", json=body)).status_code == 400
            preview = (await client.post("/console/advice/preview", json={})).json()
            assert not preview["ready"] and not preview["destination"]
            assert preview["body"]["input"] == advisor.inputs(advisor.evidence(example()))
            for value in ["999999", "xiong1", "private-title", "sensitive", "credential"]:
                assert value not in str(preview)
            for body in [{"scope": "none"}, {"ref": []}, {"key": "test"}]:
                assert (await client.post("/console/advice/preview", json=body)).status_code == 400
            assert not (await client.post("/console/advice", json={})).json()["ok"]
            for body in [
                None,
                {},
                {"version": 0, "profile": []},
                {"version": 0, "profile": {"id": []}},
            ]:
                assert (await client.post("/console/models/save", json=body)).status_code in (
                    400,
                    409,
                )
            assert not (await app.state.advisor.status())["profiles"]

    asyncio.run(check())


def test_minimal_advice_distinguishes_historical_and_budget_signals():
    data = example()
    acc = data["accounts"]["xiong1"]
    original = acc["assets"][0]
    acc["assets"] += [
        {**original, "days": -1},
        {
            **original,
            "days": 0,
            "warnings": [{"kind": "到期", "level": 3, "title": "已过到期时间"}],
        },
        {**original, "days": 1, "warnings": [{"kind": "关联", "level": 1}]},
        {**original, "days": 1, "warnings": [{"kind": "备份", "level": 1}]},
    ]
    data["budgets"] = {
        "plans": {"default": {"limits": {"company": 1, "xiong1": 999998}, "warning": 85}}
    }
    facts = advisor.evidence(data)["facts"]
    assert facts["未来七天独立到期"] == 1 and facts["已到期未核实"] == 2
    assert facts["风险类别"]["预算"] == 1
    assert "99999" not in json.dumps(facts)
    acc["history"]["2030-01"]["stale"] = True
    facts = advisor.evidence(data)["facts"]
    assert "预算" not in facts["风险类别"] and facts["未取得本月有效账单的账号"] == 1


def test_unauthorized_and_duplicate_callbacks_persist(tmp_path, monkeypatch):
    def forbid(*args, **kwargs):
        raise AssertionError("unexpected real conversation")

    monkeypatch.setattr(streaming, "direct_reply", forbid)
    monkeypatch.setattr(httpx, "AsyncClient", forbid)
    monkeypatch.setattr(channel.websockets, "connect", forbid)
    result = asyncio.run(streaming.matrix())
    assert result["passed"] == result["total"] == 64 and not result["sent"]
    store = Store(tmp_path / "work.db")
    router = streaming.Router({}, store, forbid)
    assert router.reserve("m-1")
    assert not streaming.Router({}, store, forbid).reserve("m-1")
    assert streaming.subscribe(SimpleNamespace(state=SimpleNamespace(cfg={}))) is None


@pytest.mark.parametrize(
    "invalid",
    [
        {"accounts": "xiong1", "role": "ops"},
        {"accounts": ["xiong1"], "role": "ops", "cost": "false"},
        {"accounts": ["xiong1"], "role": "owner"},
        {"accounts": [], "role": "viewer"},
        {"accounts": ["*"], "role": "finance"},
    ],
)
def test_bad_role_mapping_is_not_authority(invalid):
    cfg = {"users": {"root": {"role": "admin"}, "tester": invalid}, "corp": "lab"}
    with pytest.raises(ValueError):
        streaming.validate_users(cfg)
    cfg["users"]["tester"] = {"accounts": ["xiong1"], "role": "ops", "cost": False}
    streaming.validate_users(cfg)


def test_stream_gateway_and_cancel():
    url = channel.WSS + ":443/connect"
    assert channel.connection_url({"endpoint": url, "ticket": "a+b"}) == url + "?ticket=a%2Bb"
    for endpoint in [
        url + "?other",
        "ws://invalid.example.org",
        channel.WSS + ".example.org/connect",
    ]:
        with pytest.raises(ValueError):
            channel.connection_url({"endpoint": endpoint, "ticket": "t"})

    async def run():
        received = asyncio.Event()
        state = {"mode": "connecting", "failures": 0}

        async def gateway(client):
            return "wss://unused.example.org/"

        async def messages():
            yield '{"type":"mock"}'
            await asyncio.Event().wait()

        @asynccontextmanager
        async def local(url, **kwargs):
            yield messages()

        async def handle(frame):
            assert frame["type"] == "mock"
            received.set()

        client = SimpleNamespace(
            pre_start=lambda: None, route_message=handle, TAG_DISCONNECT="exit"
        )
        task = asyncio.create_task(channel.listen(client, state, gateway, local))
        await asyncio.wait_for(received.wait(), 2)
        assert state["mode"] == "subscribed" and state["connected_at"] > 0
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert state["mode"] == "stopped" and client.websocket is None

    asyncio.run(run())


def test_probe_failure_revokes_active(tmp_path):
    calls = []

    def reply(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, json=lab.synthetic("chat", "OK"))
        return httpx.Response(401, text="test-only")

    async def run():
        advisor_instance = advisor.Advisor(tmp_path, httpx.MockTransport(reply))
        ident = (
            await advisor_instance.configure("save", {"version": 0, "profile": profile("chat")})
        )["id"]
        assert (await advisor_instance.configure("test", {"version": 1, "id": ident}))["ok"]
        await advisor_instance.configure("activate", {"version": 2, "id": ident})
        advisor_instance.probe_at = 0
        assert not (await advisor_instance.configure("test", {"version": 3, "id": ident}))["ok"]
        assert not external.Profiles(tmp_path).current()
        assert not (await advisor_instance.status())["ready"]

    asyncio.run(run())
