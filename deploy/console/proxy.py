"""Authenticated PC to collector boundary. Never forward browser-supplied identity headers."""

import httpx
from fastapi import HTTPException, Request

from . import scope, views, work


def attach(app):
    @app.get("/console/accounts")
    @app.post("/console/accounts/{name}/{op}")
    @app.get("/console/costs")
    @app.get("/console/costs/progress")
    @app.post("/console/costs/budget")
    @app.post("/console/costs/sync")
    async def account_proxy(request: Request, name: str = "", op: str = ""):
        if request.headers.get("X-CloudOps") != "local":
            raise HTTPException(403)
        cost = request.url.path in (
            "/console/costs",
            "/console/costs/progress",
            "/console/costs/sync",
            "/console/costs/budget",
        )
        path = request.url.path if cost else "/console/accounts"
        user = request.state.user
        headers = {"X-CloudOps": "local", "Content-Type": "application/json"}
        content = None
        if request.method == "POST":
            if not cost and (
                name not in ("xiong1", "xiong2", "volc", "qiniu")
                or op
                not in (
                    "save",
                    "connect",
                    "forget",
                    "sync",
                    "pause",
                    "resume",
                    "reload",
                )
            ):
                raise HTTPException(404)
            if (
                request.headers.get("content-type") != "application/json"
                or not request.headers.get("content-length", "").isdigit()
                or int(request.headers["content-length"]) > 2048
            ):
                raise HTTPException(400)
            if cost:
                headers["X-CloudOps-Accounts"] = ",".join(user["accounts"])
                payload = await work.body(request)
                partial = len(user["accounts"]) < len(scope.ACCOUNTS)
                if (
                    path.endswith("/budget")
                    and partial
                    and (
                        set(payload) != {"rev", "month", "limits"}
                        or not isinstance(payload["limits"], dict)
                        or set(payload["limits"]) != set(user["accounts"])
                    )
                ):
                    raise HTTPException(403, "仅可修改已授权账号的预算")
                if path.endswith("/sync") and payload:
                    raise HTTPException(400)
            content = await request.body()
            if not cost:
                path += f"/{name}/{op}"
        try:
            async with work.collector(42 if op == "connect" else 4) as client:
                response = await client.request(
                    request.method,
                    path,
                    content=content,
                    headers=headers,
                )
        except httpx.HTTPError:
            raise HTTPException(503, "采集服务暂时不可用") from None
        if response.status_code != 200:
            raise HTTPException(response.status_code, "采集配置无效或服务不可用")
        if request.method == "POST":
            op_label = {
                "sync": "请求同步账单" if cost else "请求同步",
                "save": "调整采集范围",
                "connect": "验证并设置只读凭据",
                "forget": "移除本机只读凭据",
                "pause": "暂停采集",
                "resume": "恢复采集",
                "reload": "重载只读身份",
                "budget": "更新本地预算",
            }
            label = op_label.get(path.split("/")[-1], "更新采集设置")
            with app.state.store.tx() as db:
                if cost and len(user["accounts"]) < len(scope.ACCOUNTS):
                    for account in user["accounts"]:
                        work.log(db, label, account)
                else:
                    work.log(db, label, name if not cost else "")
        result = response.json()
        if path == "/console/accounts":
            return views.account_status(result, user)
        if path == "/console/costs":
            return work.decorate(views.costs(result, user))
        if path == "/console/costs/progress":
            return views.progress(result, user)
        if path == "/console/costs/budget":
            return views.budgets(result, user)
        return {"ok": bool(result.get("ok"))}
