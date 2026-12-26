"""Rolling month snapshots in the collector volume, with atomic, account-bound updates."""

import asyncio
import hashlib
import json
import os
import time
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, Request

from cloudops.agents.engine import CST

from .bills import collect_month, periods
from .governance import identify
from .readers import NotReady


def write(path, payload):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf8") as f:
        os.chmod(tmp, 0o600)
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def identity(account):
    return hashlib.sha256(account.keys[0].encode()).hexdigest() if account.keys else None


def refresh_delay(month, months):
    return 3600 if month == months[-1] else 86400 if month == months[-2] else 604800


def dated_history(history, months, now):
    """Keep failed/late amounts available for audit, out of current aggregates."""
    result = {}
    for month in months:
        if month not in history:
            continue
        bill = history[month]
        # One missed refresh plus a short grace period for in-flight pagination.
        late = now.timestamp() - bill.get("at", 0) > refresh_delay(month, months) * 2 + 300
        result[month] = {**bill, "stale": late and bill.get("total") is not None}
    return result


class CostBook:
    def __init__(self, fleet, root=Path("runtime/costs")):
        self.fleet = fleet
        root.mkdir(exist_ok=True, parents=True, mode=0o700)
        self.root = root
        self.rows = {}
        self.active = set()
        self.revision = time.time_ns() // 1000000
        self.resources = {}
        self.force = False
        self.last_manual = 0
        for a in fleet.accounts.values():
            inventory = root / (a.name + "-inventory.json")
            if inventory.is_file():
                saved = json.loads(inventory.read_text(encoding="utf8"))
                if saved.get("identity") == identity(a):
                    self.resources[a.name] = saved
            path = root / (a.name + ".json")
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf8"))
                if data.get("identity") == identity(a):
                    self.rows[a.name] = data
        self.budget_file = root / "budgets.json"
        self.budgets = (
            json.loads(self.budget_file.read_text(encoding="utf8"))
            if self.budget_file.exists()
            else {"rev": 0, "plans": {}}
        )

    def bucket(self, account):
        key = identity(account)
        if account.name not in self.rows or self.rows[account.name]["identity"] != key:
            self.rows[account.name] = {"identity": key, "history": {}}
        return self.rows[account.name]["history"]

    def snapshot(self):
        now = datetime.now(CST)
        months = periods(now.date())
        result = {}
        for name, account in self.fleet.accounts.items():
            allowed = bool(account.keys and "bill" in account.scopes)
            history = self.bucket(account) if allowed else {}
            result[name] = {
                "paused": account.paused,
                "enabled": allowed,
                "history": dated_history(history, months, now),
            }
            if allowed:
                saved = self.resources.get(name, {})
                detail = (
                    saved["data"]
                    if saved.get("identity") == identity(account)
                    else {
                        "sources": {},
                        "regions": [],
                        "failures": {"清单": "待同步"} if name.startswith("xiong") else {},
                        "at": max((v.get("at", 0) for v in history.values()), default=0),
                    }
                )
                if name.startswith("xiong") and "instances" not in account.scopes:
                    detail = {
                        **detail,
                        "regions": [],
                        "sources": {
                            k: v for k, v in detail["sources"].items() if k in ("消耗", "续费")
                        },
                        "failures": {"实例": "已暂停", **detail["failures"]},
                    }
                result[name]["inventory"] = {
                    **detail,
                    "sources": {k: len(v) for k, v in detail["sources"].items()},
                }
                result[name].update(
                    identify(
                        result[name]["history"],
                        detail,
                        months,
                        now=now,
                        provider="tencent" if name.startswith("xiong") else name,
                    )
                )
                for asset in result[name]["assets"]:
                    ref = [identity(account), name, asset["code"], asset["region"], asset["ref"]]
                    asset["id"] = hashlib.sha256(json.dumps(ref).encode()).hexdigest()[:32]
        return dict(
            accounts=result, months=months, budgets=self.effective_budgets(), **self.progress(now)
        )

    def progress(self, now=None):
        # Expiries and the rolling ledger change even if providers return no new rows.
        minute = (now or datetime.now(CST)).strftime("%Y-%m-%d %H:%M")
        return {
            "active": sorted(self.active),
            "revision": self.revision,
            "queued": sorted(self.force) if isinstance(self.force, set) else self.force,
            "as_of": minute,
        }

    def effective_budgets(self):
        # A partial editor must not freeze other accounts' inherited monthly limits.
        plans = self.budgets["plans"]
        defaults = plans.get("default", {})
        empty = dict.fromkeys(["company", *self.fleet.accounts])
        result = {}
        for month, plan in plans.items():
            base = {} if month == "default" or "warning" in plan else defaults
            result[month] = {
                "limits": {**empty, **base.get("limits", {}), **plan["limits"]},
                "warning": plan.get("warning", defaults.get("warning", 80)),
            }
        return {"rev": self.budgets["rev"], "plans": result}

    def save_budget(self, body, allowed=None):
        all_accounts = set(self.fleet.accounts)
        allowed = all_accounts if allowed is None else set(allowed)
        if not allowed or not allowed <= all_accounts:
            raise ValueError
        full = allowed == all_accounts
        expected = {"rev", "limits", "month"}
        if full:
            expected.add("warning")
        if not isinstance(body, dict) or set(body) != expected or type(body["rev"]) is not int:
            raise ValueError
        if body["rev"] != self.budgets["rev"]:
            raise HTTPException(409, "预算已更新，请刷新后重试")
        limits = body["limits"]
        if not isinstance(limits, dict) or set(limits) != (
            {"company", *allowed} if full else allowed
        ):
            raise ValueError
        if any(
            x is not None and (type(x) is not int or not 1 <= x <= 10**13) for x in limits.values()
        ):
            raise ValueError
        if full and (type(body["warning"]) is not int or not 1 <= body["warning"] <= 100):
            raise ValueError
        month = body["month"]
        if month not in ["default", *periods()]:
            raise ValueError
        plans = dict(self.budgets["plans"])
        if not full:
            plan = plans.get(month, {})
            values = {**plan.get("limits", {}), **limits}
            if "warning" not in plan and all(v is None for v in values.values()):
                plans.pop(month, None)
            else:
                plans[month] = {**plan, "limits": values, "at": int(time.time())}
        elif all(v is None for v in limits.values()):
            plans.pop(month, None)
        else:
            plans[month] = {"limits": limits, "warning": body["warning"], "at": int(time.time())}
        new = {"rev": self.budgets["rev"] + 1, "plans": plans}
        write(self.budget_file, new)
        self.budgets = new
        self.revision += 1

    async def update(self, account, force=False):
        from .accounts import failure

        if account.paused or not account.keys or "bill" not in account.scopes:
            return
        version = account.version
        months = periods()
        history = self.bucket(account)
        if account.name.startswith("xiong"):
            from .tencent_inventory import SCHEMA, inventory

            cached = self.resources.get(account.name, {})
            if cached.get("identity") != identity(account):
                cached = {}
            old = cached.get("data", {})
            if (
                force
                or old.get("schema") != SCHEMA
                or old.get("period") != months[-1]
                or time.time() - old.get("at", 0) > 3600
                or old.get("instances") != ("instances" in account.scopes)
            ):
                self.active.add(account.name)
                try:
                    info = await asyncio.to_thread(inventory, account, dict(history))
                except Exception:
                    info = {
                        "period": months[-1],
                        "schema": SCHEMA,
                        "at": int(time.time()),
                        "regions": [],
                        "failures": dict.fromkeys(["清单", *old.get("sources", {})], "查询未完成"),
                        "sources": {},
                    }
                if account.version != version:
                    return
                info["instances"] = "instances" in account.scopes
                for source, rows in old.get("sources", {}).items():
                    if (
                        (
                            source in info["failures"]
                            or ("地域" in info["failures"] and info["instances"])
                        )
                        and source not in info["sources"]
                        and (info["instances"] or source in ("消耗", "续费"))
                        and (source != "消耗" or old["period"] == months[-1])
                    ):
                        info["sources"][source] = rows
                        info["failures"][source] = "上次快照"
                saved = {"identity": identity(account), "data": info}
                write(self.root / (account.name + "-inventory.json"), saved)
                self.resources[account.name] = saved
                self.revision += 1
        for month in reversed(months):
            if account.version != version:
                return
            before = history.get(month, {})
            delay = refresh_delay(month, months)
            if before.get("error"):
                delay = 1800
            upgrade = not before.get("regions") and not before.get("error")
            if (
                not force
                and not upgrade
                and time.time() - before.get("attempt", before.get("at", 0)) < delay
            ):
                continue
            self.active.add(account.name)
            for attempt in range(3):
                if account.version != version:
                    return
                try:
                    value = await asyncio.to_thread(collect_month, account, month)
                    break
                except NotReady:
                    value = {**before, "attempt": int(time.time()), "error": "账单未出或无明细"}
                    break
                except Exception as exc:
                    if attempt < 2:
                        await asyncio.sleep(2 + attempt * 3)
                        continue
                    value = {**before, "attempt": int(time.time()), "error": failure(exc)}
            if account.version != version:
                return
            history[month] = value
            for old in list(history):
                if old not in months:
                    del history[old]
            write(self.root / (account.name + ".json"), self.rows[account.name])
            self.revision += 1
            await asyncio.sleep(0.65)

    async def single(self, account, force):
        try:
            await self.update(account, force)
        finally:
            self.active.discard(account.name)

    async def cycle(self):
        force = self.force
        self.force = False
        await asyncio.gather(
            *(
                self.single(a, force is True or (isinstance(force, set) and a.name in force))
                for a in self.fleet.accounts.values()
            )
        )

    async def run(self):
        while True:
            await self.cycle()
            for _ in range(12):
                await asyncio.sleep(2)
                if self.force:
                    break


def routes(app):
    @app.get("/console/costs")
    @app.get("/console/costs/progress")
    async def costs(request: Request):
        if request.headers.get("x-cloudops") != "local":
            raise HTTPException(403)
        book = app.state.costs
        return book.progress() if request.url.path.endswith("/progress") else book.snapshot()

    @app.post("/console/costs/{op}")
    async def save(op: str, request: Request):
        if request.headers.get("x-cloudops") != "local":
            raise HTTPException(403)
        book = app.state.costs
        # Set only by the authenticated PC process on the private Unix socket.
        header = request.headers.get("x-cloudops-accounts")
        allowed = set(book.fleet.accounts) if header is None else set(header.split(","))
        if not allowed or not allowed <= set(book.fleet.accounts):
            raise HTTPException(403)
        if op == "sync":
            if (
                book.active
                or book.force
                or time.monotonic() - book.last_manual < 60
                and book.last_manual
            ):
                raise HTTPException(409, "正在同步或操作过于频繁")
            book.last_manual = time.monotonic()
            book.force = True if allowed == set(book.fleet.accounts) else allowed
            return {"ok": True}
        if op != "budget":
            raise HTTPException(404)
        try:
            if (
                request.headers.get("content-type") != "application/json"
                or not 0 < int(request.headers.get("content-length", "0")) <= 2048
            ):
                raise ValueError
            book.save_budget(await request.json(), allowed)
        except (TypeError, ValueError):
            raise HTTPException(400, "请核对预算金额和预警比例") from None
        return book.effective_budgets()
