"""Local read-only cloud accounts. Secrets never form part of an API response."""

import asyncio
import json
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request

from cloudops.agents.engine import CST
from cloudops.vault import Vault, VaultError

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


def check_identity_document(name, data):
    profile = dict(data)
    profile_id = profile.pop("profile_id", None)
    if profile_id is not None and not re.fullmatch("[0-9a-f]{32}", profile_id):
        raise ValueError
    validate(name, profile, False)


def cloud_vault(root, **options):
    checks = {
        f"{name}.json": lambda data, name=name: check_identity_document(name, data)
        for name in READERS
    }
    return Vault(root, "collector", checks, **options)


def store_identity(path, data):
    cloud_vault(path.parent).write(path.name, data)


def read_archive(path):
    """Reject misplaced identity files instead of serving arbitrary JSON to the console."""
    archive = json.loads(path.read_text(encoding="utf8"))
    if not isinstance(archive, dict) or archive.keys() - READERS.keys():
        raise ValueError
    for periods in archive.values():
        if not isinstance(periods, dict):
            raise ValueError
        for month, entry in periods.items():
            if (
                not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month)
                or not isinstance(entry, dict)
                or entry.keys() != {"amount", "parts"}
                or type(entry["amount"]) is not int
                or not isinstance(entry["parts"], dict)
                or any(type(v) is not int for v in entry["parts"].values())
            ):
                raise ValueError
    return archive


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
        self.profile_id = None
        self.session = secrets.token_hex(12)

    @property
    def revision(self):
        return f"{self.session}-{self.version}"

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
            revision=self.revision,
            encrypted=self.source == "file" and not self.issue,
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
                                    "waiting": isinstance(exc, NotReady),
                                }
                    else:
                        self.status[kind] = {
                            **self.status.get(kind, {}),
                            "attempt": stamp,
                            "error": "账单暂未就绪",
                            "waiting": True,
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
        self.pending = {}
        self.vault = cloud_vault(self.state.parent / "identities")
        if state.is_file():
            self.saved = json.loads(state.read_text(encoding="utf8"))
        try:
            self.archive = read_archive(base / "archive.json")
        except (OSError, ValueError):
            self.import_error = True
        for acc in self.accounts.values():
            self.load_file(acc)

    def identity_path(self, acc):
        return self.state.parent / "identities" / (acc.name + ".json")

    def load_file(self, acc):
        path = self.identity_path(acc)
        pref = self.saved.get(acc.name, {})
        try:
            data = self.vault.read(path.name)
            if data is None:
                return
            profile_id = data.pop("profile_id", None)
            if pref.get("profile_id") != profile_id:
                pref = {}
            if pref:
                data.update(region=pref["region"], scopes=pref["scopes"])
            acc.configure(data, "file")
            acc.profile_id = profile_id
            if pref.get("paused"):
                acc.stop()
        except (TypeError, KeyError, AttributeError, ValueError, OSError):
            acc.issue = "只读配置无效，请检查文件与授权确认"

    def persist(self, acc):
        if acc.source != "file":
            return
        self.saved[acc.name] = {
            "region": acc.region,
            "scopes": acc.scopes,
            "paused": acc.paused,
            "profile_id": acc.profile_id,
        }
        temp = self.state.with_suffix(".tmp")
        temp.write_text(json.dumps(self.saved), encoding="utf8")
        os.replace(temp, self.state)

    def check_identity(self, acc, candidate, revision):
        if self.accounts[acc.name] is not acc or revision != acc.revision:
            raise HTTPException(409)
        if any(
            other is not acc and other.keys and other.keys[0] == candidate.keys[0]
            for other in self.accounts.values()
        ) or any(
            name != acc.name and key == candidate.keys[0] for name, key in self.pending.items()
        ):
            raise HTTPException(412)

    async def connect(self, acc, data, revision):
        candidate = Account(acc.name)
        candidate.configure(data, "file")
        self.check_identity(acc, candidate, revision)
        self.pending[acc.name] = candidate.keys[0]
        try:
            # Check only the selected read operations. Keep the running identity intact on failure.
            try:
                await asyncio.wait_for(candidate.collect(candidate.version), timeout=35)
            except TimeoutError:
                raise HTTPException(408) from None
            results = candidate.status.values()
            if not any("at" in r for r in results) or any(
                r.get("error") and not r.get("waiting") for r in results
            ):
                raise HTTPException(422)
            self.check_identity(acc, candidate, revision)
            candidate.profile_id = secrets.token_hex(16)
            self.vault.write(
                self.identity_path(acc).name, {**data, "profile_id": candidate.profile_id}
            )
            # Retire the old object so an in-flight inventory cannot switch keys mid-request.
            acc.stop()
            self.accounts[acc.name] = candidate
        finally:
            self.pending.pop(acc.name, None)

    def forget(self, acc, data):
        if set(data) != {"confirmed"} or data["confirmed"] is not True:
            raise ValueError
        if not acc.keys and not acc.issue:
            raise HTTPException(409)
        self.vault.delete(self.identity_path(acc).name)
        acc.stop()
        self.accounts[acc.name] = Account(acc.name)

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
        if name in fleet.pending:
            raise HTTPException(423)
        if op in ("save", "connect", "forget"):
            try:
                if (
                    request.headers.get("content-type") != "application/json"
                    or not 0 < int(request.headers.get("content-length", "0")) <= 2048
                ):
                    raise ValueError
                data = await request.json()
                if not isinstance(data, dict):
                    raise ValueError
                revision = data.pop("revision", None)
                # Reading a streamed body can yield to another editor.
                if name in fleet.pending:
                    raise HTTPException(423)
                if fleet.accounts[name] is not acc or revision != acc.revision:
                    raise HTTPException(409)
                if op == "connect":
                    await fleet.connect(acc, data, revision)
                elif op == "forget":
                    fleet.forget(acc, data)
                else:
                    if acc.source != "file" or data.keys() - {"region", "scopes"}:
                        raise ValueError
                    acc.configure(data)
            except VaultError:
                raise HTTPException(503, "加密存储不可用，请检查原始密钥卷与数据卷") from None
            except OSError:
                raise HTTPException(507, "本机采集卷无法写入") from None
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
            if acc.paused:
                acc.version += 1
            acc.paused = False
            acc.next_at = 0
        else:
            raise HTTPException(404)
        if op not in ("connect", "forget"):
            fleet.persist(acc)
        app.state.costs.revision += 1
        fleet.accounts[name].schedule()
        return {"ok": True}


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
attach(app)
routes(app)
