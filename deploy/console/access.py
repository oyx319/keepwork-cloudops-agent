"""Default-deny policy for the PC console, independent of the simulated DingTalk roles."""

import argparse
import asyncio
import os
import re
import time
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

from cloudops.store import Store

from . import identity, scope, work

# Only the sign-in shell, local health signal and static assets may be served anonymously.
PUBLIC_POST = {"/auth/login", "/auth/activate"}
READS = {
    "/local-status",
    "/console/accounts",
    "/console/costs",
    "/console/costs/progress",
    "/console/work",
    "/console/links",
    "/console/knowledge",
    "/console/learning",
    *("/console/resources/" + m for m in scope.RESOURCES),
}
WRITES = {
    "/auth/logout": "read",
    "/auth/activity": "read",
    "/auth/password": "read",
    "/console/costs/budget": "budget",
    "/console/costs/sync": "billing_sync",
    "/console/advice": "advice",
    "/console/advice/preview": "advice",
    "/console/stream/matrix": "replay",
    "/console/stream/replay": "replay",
    "/console/lab/protocols": "integrations",
    "/console/learning/verify": "rsi",
    "/console/learning/receipt": "rsi",
}
PATTERNS = (
    (r"/auth/users/(create|enable|disable|role|scope|reset|revoke)", "members"),
    (
        r"/console/accounts/(xiong1|xiong2|volc|qiniu)/(connect|forget|reload|save|pause|resume)",
        "credentials",
    ),
    (r"/console/accounts/(xiong1|xiong2|volc|qiniu)/sync", "sync"),
    (r"/console/models/(save|activate|disable|delete|test)", "integrations"),
    (r"/console/stream/credentials/(save|remove)", "integrations"),
    (r"/console/work/[a-f0-9]{32}/(track|untrack|submit)", "track"),
    (r"/console/work/[a-f0-9]{32}/(return|review)", "review"),
    (r"/console/drill/(start|end)", "drill"),
    (r"/console/replay/[a-zA-Z0-9_.-]+", "rsi"),
    (r"/console/learning/drafts/[a-zA-Z0-9_.-]+", "rsi"),
)


def permission(method, path):
    if method == "GET":
        if path in READS:
            return "read"
        return {"/auth/users": "members", "/console/learning/packet": "rsi"}.get(path)
    if method == "POST":
        if path in WRITES:
            return WRITES[path]
        return next((cap for pattern, cap in PATTERNS if re.fullmatch(pattern, path)), None)
    return None


def server_host():
    host = os.getenv("CLOUDOPS_CONSOLE_HOST")
    if host is not None and (
        len(host) > 253
        or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
    ):
        raise ValueError("CLOUDOPS_CONSOLE_HOST requires one lowercase DNS name")
    return host


def cookie(request):
    if getattr(request.app.state, "console_host", None):
        return "__Host-cloudops"
    return "kw_cloudops_" + str(request.url.port or 80)


def signed_in(request):
    return identity.session(
        request.app.state.store, request.headers["host"], request.cookies.get(cookie(request), "")
    )


def refuse(status):
    return JSONResponse(
        {"detail": "请重新登录" if status == 401 else "没有此项操作权限"}, status_code=status
    )


async def check(request, call_next):
    path = request.scope["path"]
    method = request.method
    headers = request.headers
    host = getattr(request.app.state, "console_host", None)
    if host:
        if request.scope["scheme"] != "https" or headers.getlist("host") != [host]:
            return refuse(403)
        if path == "/local-probe.js" or path.startswith("/console/drill/"):
            return refuse(403)
        if (
            path.startswith("/ui/")
            and path not in {"/ui/logo.svg", "/ui/login.js", "/ui/style.css", "/ui/access.css"}
            and not await asyncio.to_thread(signed_in, request)
        ):
            return refuse(401)
    if method == "GET" and path == "/healthz":
        result = await call_next(request)
        return JSONResponse(
            {
                "status": "ok" if result.status_code == 200 else "degraded",
                "monitoring": bool(request.app.state.cfg.get("monitor")),
            },
            status_code=result.status_code,
        )
    if method == "GET" and (path == "/local-probe.js" or path.startswith("/ui/")):
        return await call_next(request)
    if method == "GET" and path == "/":
        request.state.user = await asyncio.to_thread(signed_in, request)
        return await call_next(request)
    if headers.get("x-cloudops") != "local" or headers.get("sec-fetch-site") not in (
        None,
        "same-origin",
    ):
        return refuse(403)
    if method != "GET" and (
        method != "POST"
        or len(headers.getlist("origin")) != 1
        or headers.get("origin") != request.url.scheme + "://" + headers.get("host", "")
    ):
        return refuse(403)
    if (method == "POST" and path in PUBLIC_POST) or (method == "GET" and path == "/auth/session"):
        return await call_next(request)
    user = await asyncio.to_thread(signed_in, request)
    if not user or headers.get("x-cloudops-session") != user["tag"]:
        return refuse(401)
    required = permission(method, path)
    if not required or required not in user["permissions"] or not scope.permits(user, path):
        if required and method == "POST":
            with request.app.state.store.tx() as db:
                work.log(db, "拒绝越权操作 · " + required, actor=user["name"])
        return refuse(403)
    request.state.user = user
    ctx = work.current_actor.set(user["name"])
    try:
        return await call_next(request)
    finally:
        work.current_actor.reset(ctx)


async def guard(request, call_next):
    # Serialize administrative account changes with credential writes. A role change
    # never takes effect in the middle of an already-authorized credential request.
    required = permission(request.method, request.scope["path"])
    if request.method == "POST" and (
        required
        in {
            "members",
            "credentials",
            "integrations",
            "budget",
            "billing_sync",
            "sync",
            "review",
            "track",
        }
        or request.scope["path"] == "/auth/password"
    ):
        async with request.app.state.access_lock:
            return await check(request, call_next)
    return await check(request, call_next)


def clear_cookie(request):
    response = JSONResponse({"ok": True})
    response.delete_cookie(
        cookie(request),
        path="/",
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )
    return response


def attach(app):
    @app.get("/auth/session")
    def status(request: Request):
        user = signed_in(request)
        return {
            "user": user,
            "initialized": bool(user) or identity.initialized(app.state.store),
            "desktop": os.getenv("CLOUDOPS_PC_DESKTOP") == "1",
            **({"server": True} if getattr(app.state, "console_host", None) else {}),
        }

    @app.post("/auth/activate")
    @app.post("/auth/login")
    async def login(request: Request):
        body = await work.body(request, 4096)
        token = await asyncio.to_thread(
            identity.authenticate,
            app.state.store,
            request.headers["host"],
            body,
            activate=request.scope["path"] == "/auth/activate",
            previous=request.cookies.get(cookie(request), ""),
        )
        response = JSONResponse({"ok": True})
        response.set_cookie(
            cookie(request),
            token,
            httponly=True,
            samesite="strict",
            path="/",
            secure=request.url.scheme == "https",
        )
        return response

    @app.post("/auth/activity")
    @app.post("/auth/logout")
    def touch(request: Request):
        logout = request.scope["path"] == "/auth/logout"
        key = identity.digest(request.cookies[cookie(request)])
        with app.state.store.tx() as db:
            if logout:
                db.execute("DELETE FROM pc_sessions WHERE digest=?", (key,))
                work.log(db, "退出后台", actor=request.state.user["name"])
            else:
                now = int(time.time())
                changed = db.execute(
                    "UPDATE pc_sessions SET seen=? WHERE digest=? AND seen>? AND issued>?",
                    (now, key, now - identity.IDLE, now - identity.LIFETIME),
                ).rowcount
                if not changed:
                    return refuse(401)
        return clear_cookie(request) if logout else Response(status_code=204)

    @app.post("/auth/password")
    async def update(request: Request):
        body = await work.body(request, 4096)
        await asyncio.to_thread(
            identity.change_password, app.state.store, request.state.user["name"], body
        )
        return clear_cookie(request)

    @app.get("/auth/users")
    def users():
        return identity.members(app.state.store)

    @app.post("/auth/users/{op}")
    async def update_users(op: str, request: Request):
        body = await work.body(request)
        return await asyncio.to_thread(
            identity.manage, app.state.store, request.state.user["name"], op, body
        )


def main():
    parser = argparse.ArgumentParser(
        description="Issue a one-use, 20-minute local administrator code."
    )
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("setup", help="First activation only")
    recover = sub.add_parser("recover", help="Revoke an administrator password and sessions")
    recover.add_argument("name")
    args = parser.parse_args()
    from cloudops.app import settings

    store = Store(Path(settings()["runtime"]) / "ops.db")
    work.setup(store)
    identity.setup(store)
    try:
        ticket = identity.issue_local(store, args.name if args.op == "recover" else None)
    except HTTPException as e:
        parser.exit(1, str(e.detail) + "\n")
    print("User:", ticket["name"])
    print("One-time code (20 min):", ticket["code"])


if __name__ == "__main__":
    main()
