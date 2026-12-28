"""Local auth boundaries, state transitions and compatibility with the PC endpoints."""

import asyncio
import json
import secrets
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request

from cloudops.store import Store

from . import access, identity, scope, work


async def as_admin(request, call_next):
    """Explicit principal for unit apps without the PC login middleware."""
    request.state.user = {
        **scope.defaults("admin"),
        "name": "admin",
        "role": "admin",
        "permissions": sorted(scope.ROLES["admin"]),
        "full": True,
    }
    return await call_next(request)


BASE = "http://127.0.0.1:8080"
HOST = "127.0.0.1:8080"
HEADERS = {"Origin": BASE, "X-CloudOps": "local"}
SID = "X-CloudOps-Session"
COOKIE = "kw_cloudops_8080"
REF = "d" * 32
KEY_PATHS = (
    [
        "/console/accounts/" + key + "/" + op
        for key in work.ACCOUNTS
        for op in ("connect", "forget", "save", "reload", "pause", "resume")
    ]
    + ["/console/models/" + op for op in ("save", "delete", "activate", "disable", "test")]
    + [
        "/console/stream/credentials/save",
        "/console/stream/credentials/remove",
        "/console/lab/protocols",
    ]
)


@pytest.fixture
def app(tmp_path):
    pc = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    store = pc.state.store = Store(tmp_path / "ops.db")
    work.setup(store)
    identity.setup(store)
    pc.state.access_lock = asyncio.Lock()
    pc.middleware("http")(access.guard)
    access.attach(pc)
    pc.state.calls = []

    @pc.api_route("/{path:path}", methods=["GET", "POST"])
    def echo(request: Request):
        # Reaching this method means the operation was allowed to execute.
        pc.state.calls.append(request.url.path)
        return {"actor": work.current_actor.get()}

    return pc


@asynccontextmanager
async def browser(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE, headers=HEADERS
    ) as client:
        yield client


async def session(c):
    response = (await c.get("/auth/session")).raise_for_status()
    user = response.json()["user"]
    assert user and set(user) == {
        "name",
        "role",
        "permissions",
        "expires",
        "tag",
        "accounts",
        "modules",
        "full",
    }
    c.headers[SID] = user["tag"]
    return user


async def activate(c, ticket, pw):
    payload = {"name": ticket["name"], "code": ticket["code"], "password": pw}
    result = (await c.post("/auth/activate", json=payload)).raise_for_status()
    assert result.json() == {"ok": True}
    cookie = result.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower() and "Path=/" in cookie
    return await session(c)


async def setup_admin(app, c):
    ticket = identity.issue_local(app.state.store)
    pw = secrets.token_urlsafe(28)
    user = await activate(c, ticket, pw)
    assert user["role"] == "admin" and "credentials" in user["permissions"]
    return pw


async def member(c, name):
    data = (await c.get("/auth/users")).raise_for_status().json()
    assert "password" not in json.dumps(data) and "invitation" not in json.dumps(data)
    return next(row for row in data["users"] if row["name"] == name)


async def edit(c, op, name, **kwargs):
    row = await member(c, name)
    payload = {"name": name, "revision": row["revision"], **kwargs}
    return await c.post("/auth/users/" + op, json=payload)


def test_tls_console_boundaries(app, monkeypatch):
    for invalid in ("", "localhost", "127.0.0.1", "*.example.org", "a.test:443", "https://a.test"):
        monkeypatch.setenv("CLOUDOPS_CONSOLE_HOST", invalid)
        with pytest.raises(ValueError):
            access.server_host()
    monkeypatch.setenv("CLOUDOPS_CONSOLE_HOST", "console.example.org")
    app.state.console_host = access.server_host()
    url = "https://console.example.org"

    async def test():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=url,
            headers={"X-CloudOps": "local", "Origin": url},
        ) as c:
            assert (await c.get("/auth/session")).json()["server"]
            assert (await c.get("/ui/app.js")).status_code == 401
            assert (await c.get("/auth/session", headers={"Host": "other.test"})).status_code == 403
            r = await c.get("http://console.example.org/", headers={"X-Forwarded-Proto": "https"})
            assert r.status_code == 403
            bad = await c.post("/auth/activate", json={}, headers={"Origin": "https://other.test"})
            assert bad.status_code == 403
            await setup_admin(app, c)
            assert any(
                k.name == "__Host-cloudops" and k.secure and not k.domain_specified
                for k in c.cookies.jar
            )
            assert (await c.get("/ui/app.js")).is_success
            assert (await c.post("/console/drill/start", json={})).status_code == 403
            assert (await c.post("/auth/logout", json={})).status_code == 200
            assert (await c.get("/ui/app.js")).status_code == 401

    asyncio.run(test())


def test_auth_required_same_origin_and_unknown_operations_denied(app):
    async def test():
        async with browser(app) as c:
            assert (await c.get("/auth/session")).json()["initialized"] is False
            for url in access.READS | {"/auth/users", "/console/learning/packet"}:
                assert (await c.get(url)).status_code == 401
            for url in KEY_PATHS + list(access.WRITES) + ["/auth/users/create"]:
                assert (await c.post(url, json={}, headers={"X-Role": "admin"})).status_code == 401
            assert not app.state.calls
            pw = await setup_admin(app, c)
            for h in [
                {"Origin": "null"},
                {"Origin": "https://127.0.0.1:8080"},
                {"Sec-Fetch-Site": "cross-site"},
                {"X-CloudOps": "other"},
            ]:
                assert (await c.post("/console/models/test", json={}, headers=h)).status_code == 403
            assert (
                await c.post("/console/models/delete", json={}, headers={SID: "stale-tag"})
            ).status_code == 401
            assert (await c.post("/console/models/future-op", json={})).status_code == 403
            assert (await c.get("/console/future-api")).status_code == 403
            assert (
                await c.get("/console/accounts", headers={"host": "localhost:8080"})
            ).status_code == 401
            assert not app.state.calls
            assert (await c.post("/console/models/save", json={})).json()["actor"] == "admin"
            old = c.cookies[COOKIE]
            tag = c.headers[SID]
            assert (await c.post("/auth/logout")).status_code == 200 and COOKIE not in c.cookies
            assert identity.session(app.state.store, HOST, old) is None
            assert (await c.post("/auth/login", json={"name": "Admin", "password": pw})).is_success
            assert c.cookies[COOKIE] != old and c.headers[SID] == tag
            assert (await c.get("/console/work")).status_code == 401
            await session(c)
            assert (await c.get("/console/work")).status_code == 200

    asyncio.run(test())


@pytest.mark.parametrize("role", ["viewer", "ops", "finance", "admin"])
def test_role_matrix_does_not_trust_role_in_request(app, role):
    async def test():
        async with browser(app) as admin, browser(app) as other:
            await setup_admin(app, admin)
            name = "new_" + role
            invite = (
                (
                    await admin.post(
                        "/auth/users/create",
                        json={"role": role, "name": name, **scope.defaults(role)},
                    )
                )
                .raise_for_status()
                .json()
            )
            user = await activate(other, invite, secrets.token_urlsafe(24))
            assert user["role"] == role
            other.headers.update({"X-Role": "admin", "X-Username": "admin"})
            for url in access.READS:
                result = await other.get(url)
                if url.startswith("/console/costs") and role not in scope.FINANCIAL:
                    assert result.status_code == 403
                else:
                    assert result.json() == {"actor": name}
            managers = {"admin"}
            operators = {"admin", "ops"}
            finances = {"admin", "finance"}
            matrix = [
                (KEY_PATHS, managers),
                (
                    [
                        "/console/accounts/xiong2/sync",
                        "/console/advice",
                        "/console/advice/preview",
                        "/console/learning/receipt",
                        "/console/replay/login",
                        "/console/drill/start",
                        "/console/stream/replay",
                        "/console/stream/matrix",
                        "/console/learning/verify",
                        "/console/learning/drafts/" + REF,
                        "/console/work/" + REF + "/track",
                        "/console/work/" + REF + "/submit",
                    ],
                    operators,
                ),
                (
                    [
                        "/console/work/" + REF + "/return",
                        "/console/work/" + REF + "/review",
                        "/console/costs/budget",
                    ],
                    finances,
                ),
                (["/console/costs/sync"], finances),
            ]
            for paths, allowed in matrix:
                for url in paths:
                    count = len(app.state.calls)
                    result = await other.post(url + "?role=admin", json={"role": "admin"})
                    assert result.status_code == (200 if role in allowed else 403), url
                    assert len(app.state.calls) == count + int(role in allowed)
            assert (await other.get("/auth/users")).status_code == (200 if role == "admin" else 403)
            assert (await other.get("/console/learning/packet")).status_code == (
                200 if role in operators else 403
            )
            if role != "admin":
                assert (
                    await other.post("/auth/users/create", json={"name": "spare", "role": "admin"})
                ).status_code == 403
                assert (
                    await other.post("/auth/users/role", json={"name": name, "role": "admin"})
                ).status_code == 403
                assert any(
                    row["actor"] == name and "越权" in row["event"]
                    for row in work.snapshot(app.state.store)["history"]
                )

    asyncio.run(test())


def test_admin_issued_activation_changes_and_revocation(app):
    async def test():
        async with browser(app) as a, browser(app) as b:
            await setup_admin(app, a)
            for op in ("disable", "reset", "revoke", "role"):
                assert (
                    await edit(a, op, "admin", **({"role": "ops"} if op == "role" else {}))
                ).status_code == 409
            for info in [
                {"name": "invalid user", "role": "viewer"},
                {"name": "staff", "role": "owner"},
                {"name": "staff", "role": "ops", "enabled": True},
            ]:
                assert (await a.post("/auth/users/create", json=info)).status_code == 400
            item = {"name": "staff", "role": "ops"}
            old = (await a.post("/auth/users/create", json=item)).raise_for_status().json()
            assert (
                await a.post("/auth/users/create", json={**item, "name": "STAFF"})
            ).status_code == 409
            pw = secrets.token_urlsafe(24)
            stale = (await member(a, "staff"))["revision"]
            new = (await edit(a, "reset", "staff")).raise_for_status().json()
            assert (
                await a.post("/auth/users/disable", json={"revision": stale, "name": "staff"})
            ).status_code == 409

            async def rejected(invite):
                r = await b.post(
                    "/auth/activate", json={"name": "staff", "password": pw, "code": invite["code"]}
                )
                assert r.status_code == 401

            await rejected(old)
            await activate(b, new, pw)
            await rejected(new)
            assert (await member(a, "staff"))["sessions"] == 1
            assert (await edit(a, "role", "staff", role="viewer")).is_success
            assert (await b.post("/console/drill/start")).status_code == 401

            async def login():
                return await b.post("/auth/login", json={"name": "staff", "password": pw})

            assert (await login()).is_success
            assert (await session(b))["role"] == "viewer"
            assert (await b.post("/console/drill/start")).status_code == 403
            assert (await edit(a, "revoke", "staff")).is_success
            assert (await b.get("/console/work")).status_code == 401
            assert (await login()).is_success
            await session(b)
            assert (await edit(a, "disable", "staff")).is_success
            assert (await b.get("/console/accounts")).status_code == 401
            assert (await login()).status_code == 401
            assert (await edit(a, "enable", "staff")).is_success
            assert (await b.get("/console/accounts")).status_code == 401
            assert (await login()).is_success
            await session(b)
            fresh = (await edit(a, "reset", "staff")).raise_for_status().json()
            assert (await b.get("/console/accounts")).status_code == 401
            assert (await login()).status_code == 401
            await activate(b, fresh, secrets.token_urlsafe(24))
            history = work.snapshot(app.state.store)["history"]
            assert any(
                r["actor"] == "admin" and r["ref"] == "staff" and "角色" in r["event"]
                for r in history
            )
            for private in (pw, new["code"], old["code"], fresh["code"], b.cookies[COOKIE]):
                assert private.encode() not in app.state.store.path.read_bytes()
                assert private not in str(history)

    asyncio.run(test())


def test_one_time_local_setup_password_change_and_recovery(app):
    async def test():
        store = app.state.store
        async with browser(app) as a, browser(app) as b:
            pw = await setup_admin(app, a)
            with pytest.raises(HTTPException):
                identity.issue_local(store)
            with pytest.raises(HTTPException):
                identity.issue_local(store, "missing")
            creds = {"name": "admin", "password": pw}
            assert (await b.post("/auth/login", json=creds)).is_success
            await session(b)
            new = secrets.token_urlsafe(24)
            for bad in ({"current": pw, "password": "too-short"}, {"current": new, "password": pw}):
                assert (await a.post("/auth/password", json=bad)).status_code == 400
            assert (
                await a.post("/auth/password", json={"current": pw, "password": new})
            ).is_success
            assert (await b.get("/console/work")).status_code == 401
            assert (await a.post("/auth/login", json=creds)).status_code == 401
            assert (await a.post("/auth/login", json={"name": "admin", "password": new})).is_success
            await session(a)
            ticket = identity.issue_local(store, "admin")
            assert (await a.get("/console/work")).status_code == 401
            assert (
                await a.post("/auth/login", json={"name": "admin", "password": new})
            ).status_code == 401
            await activate(b, ticket, secrets.token_urlsafe(24))
            assert (await b.get("/auth/users")).is_success
            with store.tx() as db:
                assert (
                    db.execute("SELECT password FROM pc_users")
                    .fetchone()[0]
                    .startswith("$argon2id$")
                )
            assert all(x.encode() not in store.path.read_bytes() for x in (pw, new, ticket["code"]))

    asyncio.run(test())


def test_expiry_throttle_and_session_persistence(app, monkeypatch):
    store = app.state.store
    now = [1_900_000_000]
    monkeypatch.setattr(identity, "time", type("Clock", (), {"time": lambda: now[0]}))
    ticket = identity.issue_local(store)
    now[0] += identity.SETUP_TTL
    raw = {"name": "admin", "password": secrets.token_urlsafe(24)}
    with pytest.raises(HTTPException) as blocked:
        identity.authenticate(store, HOST, {**raw, "code": ticket["code"]}, activate=True)
    assert blocked.value.status_code == 401
    ticket = identity.issue_local(store)
    key = identity.authenticate(store, HOST, {**raw, "code": ticket["code"]}, activate=True)
    for _ in range(5):
        with pytest.raises(HTTPException) as err:
            identity.authenticate(store, HOST, {**raw, "password": secrets.token_urlsafe(24)})
        assert err.value.status_code == 401
    with pytest.raises(HTTPException) as err:
        identity.authenticate(store, HOST, raw)
    assert err.value.status_code == 429
    now[0] += identity.WINDOW
    restarted = Store(store.path)
    identity.setup(restarted)
    assert identity.session(restarted, HOST, key)
    now[0] += identity.IDLE - identity.WINDOW
    assert not identity.session(restarted, HOST, key)  # Reading did not extend the deadline.
    fresh = identity.authenticate(restarted, HOST, raw)
    now[0] += identity.LIFETIME
    with store.tx() as db:
        db.execute("UPDATE pc_sessions SET seen=?", (now[0] - 1,))
    assert identity.session(restarted, HOST, fresh) is None


def test_tab_activity_and_expiry_during_use(app, monkeypatch):
    now = [1_900_000_000]
    monkeypatch.setattr(identity, "time", type("Clock", (), {"time": lambda: now[0]}))
    monkeypatch.setattr(access, "time", identity.time)

    async def test():
        async with browser(app) as c:
            await setup_admin(app, c)
            for _ in range(16):
                now[0] += identity.IDLE - 1
                assert (await c.post("/auth/activity")).status_code == 204
                assert (await c.get("/console/work")).is_success
            now[0] += 16
            assert (await c.post("/auth/activity")).status_code == 401
            assert (await c.get("/auth/session")).json()["user"] is None

    asyncio.run(test())


def test_rollover_and_role_grants_are_atomic(app):
    from concurrent.futures import ThreadPoolExecutor

    store = app.state.store
    ticket = identity.issue_local(store)

    def attempt(_):
        try:
            identity.authenticate(
                store,
                HOST,
                {"name": "admin", "password": secrets.token_urlsafe(24), "code": ticket["code"]},
                activate=True,
            )
            return 200
        except HTTPException as err:
            return err.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == [200, 401]
    other = identity.manage(
        store, "admin", "create", {"name": "safety", "role": "admin", **scope.defaults("admin")}
    )
    key = identity.authenticate(
        store,
        HOST,
        {"name": "safety", "password": secrets.token_urlsafe(24), "code": other["code"]},
        activate=True,
    )
    revs = {u["name"]: u["revision"] for u in identity.members(store)["users"]}

    def disable(pair):
        actor, target = pair
        try:
            identity.manage(store, actor, "disable", {"name": target, "revision": revs[target]})
            return 200
        except HTTPException as err:
            return err.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(disable, [("admin", "safety"), ("safety", "admin")])) == [200, 403]
    users = identity.members(store)["users"]
    assert sum(u["enabled"] for u in users) == 1
    assert bool(identity.session(store, HOST, key)) == bool(
        next(u["enabled"] for u in users if u["name"] == "safety")
    )


@pytest.mark.parametrize("permissions", [[], ["rsi"]])
def test_brain_cli_session_logout_even_on_error(monkeypatch, permissions):
    from deploy import sync_brain

    secret = secrets.token_urlsafe(32)
    monkeypatch.setattr(sync_brain.getpass, "getpass", lambda _: secret)
    calls = []

    def server(request):
        path = request.url.path
        calls.append(path)
        if path == "/auth/login":
            assert json.loads(request.content) == {"name": "staff", "password": secret}
        elif path == "/auth/session":
            return httpx.Response(200, json={"user": {"tag": "tab", "permissions": permissions}})
        else:
            assert request.headers[SID] == "tab" and path == "/auth/logout"
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(server), base_url=BASE) as client:
        with pytest.raises(RuntimeError if permissions else SystemExit):
            with sync_brain.console_session(client, "staff"):
                raise RuntimeError("interrupted export")
    assert calls == ["/auth/login", "/auth/session", "/auth/logout"]
