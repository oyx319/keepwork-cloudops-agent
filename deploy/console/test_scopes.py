"""Exercise the actual PC middleware, account proxy, projections and collector without a network."""

import asyncio
import json
import secrets
import time
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI

from cloudops.policies.access import can_read
from cloudops.store import Store

from . import access, accounts, advisor, costbook, identity, proxy, scope, streaming, views, work
from .test_access import HOST, activate, browser, edit, member, session, setup_admin

OWN = "2" * 32
OTHER = "1" * 32
MONEY = 97531119
HIDDEN = 98642229
MONTH = costbook.periods()[-1]
ACCOUNT = "xiong2"
LIMITS = {"xiong1": HIDDEN, ACCOUNT: MONEY, "volc": 2000, "qiniu": 3000, "company": HIDDEN}


def ledger(book):
    results = {}
    for name in scope.ACCOUNTS:
        own = name == ACCOUNT
        amount = MONEY if own else HIDDEN
        item = {
            "id": OWN if own else OTHER,
            "ref": "vm-visible" if own else "vm-hidden",
            "product": "CVM",
            "state": "RUNNING",
            "region": "ap-test",
            "level": 3,
            "expire": "2030-01-01",
            "days": 5,
            "renewal": "手动续费",
            "cpu": {"p95": 3, "peak": 4, "cost": amount},
            "sources": ["账单", "CVM"],
            "bills": {MONTH: amount},
            "used": amount,
            "extra": amount,
            "direct": True,
            "warnings": [
                {"kind": "费用", "level": 3, "title": f"费用增加 ¥{amount}", "action": "核查金额"},
                {"kind": "核验", "level": 1, "title": "零费用计费项", "action": "核实账单"},
                {
                    "kind": "优化",
                    "level": 2,
                    "title": "低负载",
                    "action": "核实负载",
                    "bill": amount,
                },
                {"kind": "到期", "level": 1, "title": "即将到期", "action": "检查续费"},
            ],
        }
        results[name] = {
            "enabled": True,
            "paused": False,
            "assets": [item],
            "inventory": {"at": 123, "other": amount},
            "history": {
                MONTH: {"total": amount, "lines": [["cvm", item["ref"], "资源", amount, "same"]]}
            },
        }
    return {
        "accounts": results,
        "months": [MONTH],
        "budgets": book.effective_budgets(),
        **book.progress(),
    }


@pytest.fixture
def pc(tmp_path, monkeypatch):
    app = FastAPI()
    store = app.state.store = Store(tmp_path / "ops.db")
    work.setup(store)
    identity.setup(store)
    app.state.access_lock = asyncio.Lock()
    app.state.advisor = advisor.Advisor(tmp_path / "private")
    app.middleware("http")(access.guard)
    for attach in (access.attach, work.attach, proxy.attach, advisor.attach, streaming.attach):
        attach(app)
    with store.tx() as db:
        for ref, name in [(OWN, ACCOUNT), (OTHER, "xiong1")]:
            db.execute(
                "INSERT INTO console_cases VALUES(?,?,?,?,?,?)",
                (ref, name, "new", 1, "hidden-digest", 100),
            )
            work.log(db, "开始跟进", name, ref)
        work.log(db, "更新本地预算", ref=str(MONEY))
        work.log(db, "未知 " + str(MONEY), ACCOUNT, OWN)
    local = FastAPI()
    fleet = local.state.fleet = accounts.Fleet(tmp_path, tmp_path / "prefs.json")
    book = app.state.book = local.state.costs = costbook.CostBook(fleet, tmp_path / "book")
    book.save_budget({"month": "default", "limits": LIMITS, "warning": 75, "rev": 0})
    monkeypatch.setattr(book, "snapshot", lambda: ledger(book))
    for name, a in fleet.accounts.items():
        value = MONEY if name == ACCOUNT else HIDDEN
        a.scopes = ["balance", "bill", "instances"]
        a.status = {
            "balance": {"value": value, "at": 1},
            "bill": {"value": value, "at": 1},
            "instances": {
                "at": 2,
                "value": {"total": 3, "running": 2, "expires": ["2030-01-01"], "unknown": value},
            },
        }
        fleet.archive[name] = {MONTH: {"amount": value}}
    accounts.attach(local)
    costbook.routes(local)
    calls = app.state.calls = []

    @local.middleware("http")
    async def record(request, call_next):
        calls.append((request.url.path, request.headers.get("x-cloudops-accounts")))
        return await call_next(request)

    def collector(timeout):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=local), base_url="http://collector"
        )

    monkeypatch.setattr(work, "collector", collector)
    return app


@asynccontextmanager
async def principal(app, role, modules, assigned=None):
    async with browser(app) as admin, browser(app) as user:
        await setup_admin(app, admin)
        target = {
            "name": "tester",
            "role": role,
            "accounts": assigned if assigned is not None else [ACCOUNT],
            "modules": modules,
        }
        invite = (await admin.post("/auth/users/create", json=target)).raise_for_status().json()
        pw = secrets.token_urlsafe(26)
        await activate(user, invite, pw)
        user.headers.update({"X-CloudOps-Accounts": "xiong1,qiniu", "X-Role": "admin"})
        yield admin, user, pw


@pytest.mark.parametrize("role", ["viewer", "ops", "admin", "finance"])
def test_operational_modules_cannot_return_costs_without_billing_grant(pc, role):
    async def check():
        async with principal(pc, role, ["accounts", "logs", "links", *scope.RESOURCES]) as (
            _,
            user,
            _pw,
        ):
            for url in (
                "/console/costs",
                "/console/costs/progress",
                "/auth/users",
                "/local-status",
                "/console/knowledge",
            ):
                assert (await user.get(url)).status_code == 403
            for path in (
                "costs/budget",
                "costs/sync",
                "accounts/xiong1/connect",
                "accounts/xiong1/sync",
                "stream/credentials/remove",
                "models/test",
            ):
                assert (await user.post("/console/" + path, json={})).status_code == 403
            assert not pc.state.calls
            for endpoint in [
                "accounts",
                "work",
                *["resources/" + name for name in scope.RESOURCES],
            ]:
                response = (await user.get("/console/" + endpoint)).raise_for_status()
                for hidden in (
                    str(MONEY),
                    str(HIDDEN),
                    "vm-hidden",
                    "xiong1",
                    "账单",
                    "¥",
                    "零费用",
                    "archive",
                    "bills",
                    "budgets",
                    '"used"',
                    "hidden-digest",
                ):
                    assert hidden not in response.text, (endpoint, hidden)
                data = response.json()
                if endpoint == "accounts":
                    assert [a["id"] for a in data["accounts"]] == [ACCOUNT]
                    item = data["accounts"][0]
                    assert ("revision" in item) == (role == "admin")
                    assert set(item["results"]) == {"instances"}
                    assert item["results"]["instances"]["value"]["total"] == 3
                elif endpoint == "work":
                    assert set(data["cases"]) == {OWN}
                    assert any(r["ref"] == OWN for r in data["history"])
                elif endpoint == "resources/overview":
                    assert data["accounts"][ACCOUNT]["critical"] == 0
                    assert "assets" not in data["accounts"][ACCOUNT]
                else:
                    assert set(data["accounts"]) == {ACCOUNT}
                    a = data["accounts"][ACCOUNT]["assets"][0]
                    assert a["id"] == OWN and a["level"] <= 2
                    assert ("expire" in a) == (
                        endpoint.split("/")[-1] in {"life", "events", "review"}
                    )
                    if endpoint in {"resources/life", "resources/health"}:
                        assert set(data["instances"]) == {ACCOUNT}
                        summary = data["instances"][ACCOUNT]
                        assert summary["total"] == 3 and "unknown" not in summary
                        assert ("running" in summary) == endpoint.endswith("health")
                        assert ("expires" in summary) == endpoint.endswith("life")

    asyncio.run(check())


def test_review_and_ai_cannot_resolve_other_accounts_or_price_signals(pc):
    async def check():
        async with principal(pc, "ops", ["links", "review"]) as (_, user, _pw):
            report = (await user.get("/console/resources/review")).json()
            item = report["accounts"][ACCOUNT]["assets"][0]
            body = {"version": item["version"], "signal": item["signal"]}
            assert (await user.post(f"/console/work/{OTHER}/track", json=body)).status_code == 404
            assert (await user.post(f"/console/work/{OWN}/track", json=body)).json()[
                "state"
            ] == "tracking"
            assert (await user.post(f"/console/work/{OWN}/track", json=body)).status_code == 409
            assert not (await user.get("/console/work")).json()["history"]
            assert (await user.get("/console/resources/health")).status_code == 403
            url = "/console/advice/preview"
            assert (await user.post(url, json={"scope": "volc"})).status_code == 403
            assert (await user.post(url, json={"ref": OTHER})).status_code == 404
            for query in ({"scope": "all"}, {"ref": OWN}):
                reply = (await user.post(url, json=query)).raise_for_status()
                assert reply.json()["facts"]["未纳入的账号"] == 0
                assert reply.json()["facts"]["高风险项"] == 0
                for hidden in (
                    "账单",
                    "预算",
                    "财务",
                    str(MONEY),
                    str(HIDDEN),
                    "vm-hidden",
                    "vm-visible",
                    "费用",
                ):
                    assert hidden not in reply.text
            reply = await user.post(
                "/console/stream/replay", json={"role": "admin", "scenario": "账单"}
            )
            assert reply.is_success and "123.45" not in reply.text

    asyncio.run(check())


def test_legacy_ding_cost_exception_is_ignored():
    cfg = {"users": {"tester": {"role": "ops", "cost": True, "accounts": [ACCOUNT]}}}
    assert not can_read(cfg, "tester", {"account": ACCOUNT, "category": "cost"})
    assert not streaming.allowed(cfg, "tester", ACCOUNT, "cost")


@pytest.mark.parametrize("role", ["finance", "admin"])
def test_partial_ledger_and_budget_authentication_in_both_directions(pc, role):
    async def check():
        async with principal(pc, role, ["cost", "accounts"]) as (admin, user, _pw):
            book = pc.state.book
            book.active = {"xiong1", "xiong2"}
            url = "/console/costs"
            page = (await user.get(url)).raise_for_status()
            assert str(MONEY) in page.text
            rows = (await user.get("/console/accounts")).raise_for_status()
            assert set(rows.json()["archive"]) == {ACCOUNT}
            assert len(rows.json()["accounts"][0]["results"]) == 3
            progress = (await user.get(url + "/progress")).json()
            assert progress["active"] == [ACCOUNT]
            for data in (rows.text, page.text, json.dumps(progress)):
                for text in (str(HIDDEN), "company", "xiong1", "vm-hidden", "inventory", "assets"):
                    assert text not in data
            assert (await user.get("/console/work")).status_code == 403
            assert (await user.get("/console/resources/life")).status_code == 403
            book.active.clear()
            body = {"month": MONTH, "rev": 1, "limits": {ACCOUNT: 88888}}
            for bad in (
                {**body, "warning": 15},
                {**body, "limits": {"company": 25}},
                {**body, "limits": {ACCOUNT: 25, "xiong1": 10}},
                {**body, "accounts": ["xiong1"]},
                {**body, "limits": {}},
            ):
                assert (await user.post(url + "/budget", json=bad)).status_code == 403
            assert not any(p.endswith("budget") for p, _ in pc.state.calls)
            saved = (await user.post(url + "/budget", json=body)).raise_for_status()
            assert pc.state.calls[-1] == (url + "/budget", ACCOUNT)
            assert str(HIDDEN) not in saved.text and "company" not in saved.text
            assert saved.json()["plans"][MONTH] == {"limits": body["limits"], "warning": 75}
            assert (await user.post(url + "/budget", json=body)).status_code == 409
            full = (await admin.get(url)).json()
            assert full["budgets"]["plans"][MONTH]["limits"] == {**LIMITS, ACCOUNT: 88888}
            assert full["budgets"]["plans"]["default"]["limits"] == LIMITS
            modified = {**LIMITS, "volc": 3422, "company": 1250000}
            (
                await admin.post(
                    url + "/budget",
                    json={"month": "default", "rev": 2, "limits": modified, "warning": 90},
                )
            ).raise_for_status()
            reloaded = costbook.CostBook(book.fleet, book.root)
            effective = reloaded.effective_budgets()["plans"][MONTH]
            assert effective["warning"] == 90 and effective["limits"] == {
                **modified,
                ACCOUNT: 88888,
            }
            assert (await user.post(url + "/sync", json={"all": True})).status_code == 400
            (await user.post(url + "/sync", json={})).raise_for_status()
            assert pc.state.calls[-1] == (url + "/sync", ACCOUNT) and book.force == {ACCOUNT}
            power = {}

            async def collect(a, force):
                power[a.name] = force

            book.single = collect
            await book.cycle()
            assert {k for k, v in power.items() if v} == {ACCOUNT}
            book.force = {"volc"}
            assert not (await user.get(url + "/progress")).json()["queued"]

    asyncio.run(check())


def test_grants_are_validated_and_an_update_revokes_all_tabs(pc):
    async def check():
        async with (
            principal(pc, "ops", ["health", "accounts"]) as (admin, user, pw),
            browser(pc) as second,
        ):
            creds = {"name": "tester", "password": pw}
            (await second.post("/auth/login", json=creds)).raise_for_status()
            await session(second)
            assert (await user.get("/console/resources/health")).is_success
            assert (await user.get("/console/resources/overview")).status_code == 403
            assert (await user.get("/console/resources/unknown")).status_code == 403
            assert (await user.post("/console/accounts/xiong1/sync", json={})).status_code == 403
            # Reaching the unconfigured fixture collector yields 409 for this allowed operation.
            assert (await user.post("/console/accounts/xiong2/sync", json={})).status_code == 409
            assert pc.state.calls[-1][0].endswith("/xiong2/sync")
            original = await member(admin, "tester")
            assert original["sessions"] == 2
            update = {
                "name": "tester",
                "role": "finance",
                "revision": original["revision"],
                "accounts": ["volc"],
                "modules": ["cost"],
            }
            for extra in (
                {"accounts": ["unknown"]},
                {"accounts": "volc"},
                {"accounts": [{}]},
                {"accounts": ["volc", "volc"]},
                {"modules": ["payments"]},
                {"modules": ["life", "life"]},
                {"role": "ops"},
                {"role": "viewer"},
                {"modules": ["users"]},
                {"role": "admin", "modules": ["users", "accounts"]},
                {"full": True},
            ):
                assert (
                    await admin.post("/auth/users/scope", json={**update, **extra})
                ).status_code == 400
            assert (await user.post("/auth/users/scope", json=update)).status_code == 403
            assert (await admin.post("/auth/users/scope", json=update)).is_success
            assert (await admin.post("/auth/users/scope", json=update)).status_code == 409
            for old in (user, second):
                assert (await old.get("/console/accounts")).status_code == 401
                assert (await old.get("/auth/session")).json()["user"] is None
            (await user.post("/auth/login", json=creds)).raise_for_status()
            actual = await session(user)
            assert actual["accounts"] == ["volc"] and actual["modules"] == ["cost"]
            assert (await user.get("/console/accounts")).status_code == 403
            assert set((await user.get("/console/costs")).json()["accounts"]) == {"volc"}
            assert (await user.get("/console/resources/health")).status_code == 403
            assert any(
                r["ref"] == "tester" and "权限" in r["event"] and r["actor"] == "admin"
                for r in work.snapshot(pc.state.store)["history"]
            )
            assert (
                await edit(admin, "scope", "admin", role="admin", accounts=[], modules=[])
            ).status_code == 409

    asyncio.run(check())


def test_empty_and_limited_admin_never_manage_other_users_or_inherit_grants(pc):
    async def check():
        async with principal(pc, "admin", ["links", "accounts"]) as (admin, limited, pw):
            for path in ("models/disable", "stream/credentials/save", "lab/protocols", "advice"):
                assert (await limited.post("/console/" + path, json={})).status_code == 403
            assert (await limited.get("/auth/users")).status_code == 403
            assert (
                await limited.post("/auth/users/create", json={"name": "hoped", "role": "admin"})
            ).status_code == 403
            assert (
                await limited.post("/console/accounts/xiong1/connect", json={})
            ).status_code == 403
            assert (
                await limited.post("/console/accounts/xiong2/connect", json={})
            ).status_code == 409
            assert (
                await edit(admin, "scope", "tester", role="admin", accounts=[], modules=[])
            ).is_success
            identity.setup(pc.state.store)
            (
                await limited.post("/auth/login", json={"name": "tester", "password": pw})
            ).raise_for_status()
            user = await session(limited)
            assert user["permissions"] == ["read"] and user["accounts"] == user["modules"] == []
            for path in access.READS:
                assert (await limited.get(path)).status_code == 403
            assert (await limited.post("/auth/logout")).is_success
            (
                await admin.post("/auth/users/create", json={"name": "empty", "role": "finance"})
            ).raise_for_status()
            info = await member(admin, "empty")
            assert info["modules"] == info["accounts"] == []

    asyncio.run(check())


def test_old_user_table_migration_preserves_credentials_and_never_regrants(tmp_path):
    store = Store(tmp_path / "old.db")
    work.setup(store)
    legacy = identity.DDL.replace("    accounts_json TEXT NOT NULL DEFAULT '[]',\n", "").replace(
        "    modules_json TEXT NOT NULL DEFAULT '[]',\n", ""
    )
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    password_hash = identity.hash_password(secrets.token_bytes(25))
    with store.tx() as db:
        db.executescript(legacy)
        for role in scope.ROLES:
            db.execute(
                "INSERT INTO pc_users(name,role,created,last_login,enabled,password) VALUES(?,?,?,?,1,?)",
                (role, role, now, now, password_hash),
            )
        db.execute(
            "INSERT INTO pc_sessions VALUES(?,?,?,?,?,?)",
            (identity.digest(token), "tag", "ops", HOST, now, now),
        )
    identity.setup(store)
    assert identity.session(store, HOST, token) is None
    for u in identity.members(store)["users"]:
        assert {"accounts": u["accounts"], "modules": u["modules"]} == scope.defaults(u["role"])
    with store.tx() as db:
        assert all(row[0] == password_hash for row in db.execute("SELECT password FROM pc_users"))
        db.execute("UPDATE pc_users SET accounts_json='[]',modules_json='[]' WHERE name='ops'")
        db.execute("UPDATE pc_users SET accounts_json='invalid' WHERE name='viewer'")
    identity.setup(store)
    for u in identity.members(store)["users"]:
        if u["name"] in {"ops", "viewer"}:
            assert u["accounts"] == u["modules"] == []


def test_module_filters_exclude_unrelated_data_and_preserve_safe_signals(pc):
    book = pc.state.book
    data = ledger(book)
    health = views.resources(data, {"accounts": [ACCOUNT]}, "health")["accounts"][ACCOUNT][
        "assets"
    ][0]
    assert health["level"] == 0 and health["cpu"] == {"p95": 3, "peak": 4}
    assert "expire" not in health and "renewal" not in health
    assert views.asset(data["accounts"][ACCOUNT]["assets"][0], "life")["level"] == 1
    assert views.asset(data["accounts"][ACCOUNT]["assets"][0], "opt")["level"] == 2
    report = views.advice(
        data, {"accounts": [ACCOUNT], "modules": ["health", "links"], "permissions": ["advice"]}
    )
    assert not report["accounts"][ACCOUNT]["assets"][0]["warnings"]
    assert "budgets" not in report and "history" not in report["accounts"][ACCOUNT]
