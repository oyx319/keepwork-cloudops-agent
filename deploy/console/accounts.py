"""Local read-only cloud accounts. Secrets never form part of an API response."""

import asyncio
import json
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request

from cloudops.agents.engine import CST

from .costbook import CostBook, routes
from .readers import READERS, NotReady

BASE = Path("/run/cloudops-readonly")
REGIONS = {
    "xiong1": [
        "ap-guangzhou",
        "ap-shanghai",
        "ap-beijing",
        "ap-chengdu",
        "ap-hongkong",
        "ap-nanjing",
        "ap-singapore",
    ],
    "volc": ["cn-beijing", "cn-shanghai", "cn-guangzhou"],
    "qiniu": ["global"],
}
REGIONS["xiong2"] = REGIONS["xiong1"]


def validate(name, data, has_keys):
    if not isinstance(data, dict) or data.keys() - {"ak", "sk", "scopes", "region", "confirmed"}:
        raise ValueError
    scopes = data.get("scopes")
    region = data.get("region")
    allowed = ["balance", "bill"] + ([] if name == "qiniu" else ["instances"])
    if (
        region not in REGIONS[name]
        or not isinstance(scopes, list)
        or not scopes
        or not all(x in allowed for x in scopes)
    ):
        raise ValueError
    keys = None
    if not has_keys or "ak" in data or "sk" in data:
        keys = (data.get("ak"), data.get("sk"))
        if data.get("confirmed") is not True or not all(
            isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9+/_.=-]{8,256}", v) for v in keys
        ):
            raise ValueError
    return keys, region, [s for s in allowed if s in scopes]


def failure(exc):
    if isinstance(exc, NotReady):
        return "尚未出账或数据未就绪"
    # Do not serialize exceptions, URLs or upstream response bodies.
    code = str(getattr(getattr(exc, "response", None), "status_code", ""))
    reason = type(exc).__name__ + " " + code + " " + str(exc)[:500].lower()
    if any(s in reason for s in ("403", "unauthorized", "denied", "forbidden", "permission")):
        return "缺少此项读取权限"
    if any(s in reason for s in ("401", "authfailure", "signature", "accesskey", "secretid")):
        return "身份验证失败，请核对凭据及系统时间"
    if any(s in reason for s in ("timeout", "connect", "network", "ssl", "resolve")):
        return "连接异常，请检查网络或证书"
    if "429" in reason or "limitexceeded" in reason:
        return "接口限流，稍后重试"
    return "读取失败，请检查地域、权限或返回格式"


def retryable(exc):
    return isinstance(exc, (ConnectionError, TimeoutError)) or failure(exc) in (
        "连接异常，请检查网络或证书",
        "接口限流，稍后重试",
    )


class Account:
    def __init__(self, name):
        self.name = name
        self.keys = None
        self.scopes = ["balance", "bill"]
        self.region = REGIONS[name][0]
        self.status = {}
        self.next_at = 0
        self.job = None
        self.paused = False
        self.source = "none"
        self.issue = ""
        self.version = 0

    def configure(self, data, source="memory"):
        keys, region, scopes = validate(self.name, data, self.keys is not None)
        self.version += 1
        if keys is not None:
            self.keys = keys
            self.source = source
            self.status = {}
        if region != self.region:
            self.status = {}
        self.status = {k: v for k, v in self.status.items() if k in scopes}
        self.region, self.scopes = region, scopes
        self.paused = False
        self.issue = ""
        self.next_at = 0

    def stop(self, forget=False):
        self.version += 1
        self.paused = True
        if forget:
            self.keys = None
            self.source = "none"
            self.status = {}
            self.issue = ""

    def public(self):
        return dict(
            id=self.name,
            source=self.source,
            regions=REGIONS[self.name],
            region=self.region,
            scopes=self.scopes,
            results=self.status,
            issue=self.issue,
            paused=self.paused,
            busy=self.job is not None,
            next=self.next_at if self.keys and not self.paused else None,
        )

    def schedule(self):
        if self.keys and not self.paused and self.job is None and time.time() >= self.next_at:
            self.job = asyncio.create_task(self.collect(self.version))

    async def read(self, version, kind, day):
        for attempt in range(3):
            if self.version != version or self.paused or kind not in self.scopes:
                return None
            try:
                return await asyncio.to_thread(
                    READERS[self.name], self.keys, self.region, kind, day
                )
            except Exception as exc:
                if not retryable(exc) or attempt == 2:
                    raise
                await asyncio.sleep((2, 6)[attempt])

    async def collect(self, version):
        try:
            for kind in self.scopes:
                if version != self.version:
                    return
                stamp = int(time.time())
                today = datetime.fromtimestamp(stamp, CST).date()
                try:
                    value = await self.read(version, kind, today)
                    if version != self.version:
                        return
                    self.status[kind] = {
                        "at": stamp,
                        "period": today.strftime("%Y-%m"),
                        "value": value,
                    }
                except NotReady:
                    if version != self.version:
                        return
                    if self.name == "qiniu" and kind == "bill":
                        prior = today.replace(day=1) - timedelta(days=1)
                        try:
                            previous = await self.read(version, kind, prior)
                            if version == self.version:
                                self.status[kind] = {
                                    "at": stamp,
                                    "period": prior.strftime("%Y-%m"),
                                    "value": previous,
                                    "pending": True,
                                }
                        except Exception as exc:
                            if version == self.version:
                                self.status[kind] = {
                                    **self.status.get(kind, {}),
                                    "attempt": stamp,
                                    "error": failure(exc),
                                }
                    else:
                        self.status[kind] = {
                            **self.status.get(kind, {}),
                            "attempt": stamp,
                            "error": "账单暂未就绪",
                        }
                except Exception as exc:
                    if version == self.version:
                        self.status[kind] = {
                            **self.status.get(kind, {}),
                            "attempt": stamp,
                            "error": failure(exc),
                        }
            if version == self.version:
                transient = any(
                    r.get("error") in ("连接异常，请检查网络或证书", "接口限流，稍后重试")
                    for r in self.status.values()
                )
                self.next_at = int(time.time()) + (300 if transient else 3600)
        finally:
            self.job = None


class Fleet:
    def __init__(self, base=BASE, state=Path("runtime/cloud-prefs.json")):
        self.accounts = {name: Account(name) for name in READERS}
        self.state = state
        self.base = base
        self.archive = {}
        self.import_error = False
        self.saved = {}
        if state.is_file():
            self.saved = json.loads(state.read_text(encoding="utf8"))
        try:
            self.archive = json.loads((base / "archive.json").read_text(encoding="utf8"))
        except (OSError, ValueError):
            self.import_error = True
        for acc in self.accounts.values():
            self.load_file(acc)

    def load_file(self, acc):
        path = self.state.parent / "identities" / (acc.name + ".json")
        pref = self.saved.get(acc.name, {})
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if pref:
                data.update(region=pref["region"], scopes=pref["scopes"])
            acc.configure(data, "file")
            if pref.get("paused"):
                acc.stop()
        except (TypeError, KeyError, AttributeError, ValueError, OSError):
            acc.issue = "只读配置无效，请检查文件与授权确认"

    def persist(self, acc):
        if acc.source != "file":
            return
        self.saved[acc.name] = {"region": acc.region, "scopes": acc.scopes, "paused": acc.paused}
        temp = self.state.with_suffix(".tmp")
        temp.write_text(json.dumps(self.saved), encoding="utf8")
        os.replace(temp, self.state)

    async def run(self):
        try:
            while True:
                for acc in self.accounts.values():
                    acc.schedule()
                await asyncio.sleep(5)
        finally:
            jobs = [a.job for a in self.accounts.values() if a.job]
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)


def attach(app):
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            fleet = application.state.fleet = Fleet()
            costs = application.state.costs = CostBook(fleet)
            runner = asyncio.create_task(fleet.run())
            billing = asyncio.create_task(costs.run())
            try:
                yield
            finally:
                runner.cancel()
                billing.cancel()
                await asyncio.gather(runner, billing, return_exceptions=True)

    app.router.lifespan_context = lifespan

    @app.get("/console/accounts")
    async def accounts(request: Request):
        if request.headers.get("X-CloudOps") != "local":
            raise HTTPException(403)
        fleet = app.state.fleet
        return {
            "accounts": [a.public() for a in fleet.accounts.values()],
            "archive": fleet.archive,
            "archiveError": fleet.import_error,
            "period": datetime.now(CST).strftime("%Y-%m"),
        }

    @app.post("/console/accounts/{name}/{op}")
    async def change(name: str, op: str, request: Request):
        if request.headers.get("X-CloudOps") != "local":
            raise HTTPException(403)
        fleet = app.state.fleet
        if name not in fleet.accounts:
            raise HTTPException(404)
        acc = fleet.accounts[name]
        if op == "save":
            try:
                if (
                    request.headers.get("content-type") != "application/json"
                    or not 0 < int(request.headers.get("content-length", "0")) <= 2048
                ):
                    raise ValueError
                data = await request.json()
                if (
                    acc.source != "file"
                    or not isinstance(data, dict)
                    or data.keys() - {"region", "scopes"}
                ):
                    raise ValueError
                acc.configure(data)
            except (ValueError, TypeError, AttributeError):
                raise HTTPException(
                    400, "请核对地域、采集项和专用只读凭据，两个腾讯云账号不能复用密钥。"
                ) from None
        elif op == "reload":
            acc.stop(True)
            fleet.load_file(acc)
        elif not acc.keys:
            raise HTTPException(409, "请先配置只读身份")
        elif op == "pause":
            acc.stop()
        elif op in ("resume", "sync"):
            if op == "sync" and acc.paused:
                raise HTTPException(409, "请先恢复采集")
            acc.paused = False
            acc.next_at = 0
        else:
            raise HTTPException(404)
        fleet.persist(acc)
        app.state.costs.revision += 1
        acc.schedule()
        return {"ok": True}


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
attach(app)
routes(app)
