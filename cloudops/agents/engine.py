import datetime as dt
import time
import uuid

from cloudops.agents.rules import Finding, evaluate
from cloudops.store import audit, encode, notice

CST = dt.timezone(dt.timedelta(hours=8))


def record(db, account, env, f, now):
    key = (account, env, f.resource, f.rule)
    row = db.execute(
        "SELECT id,category FROM incidents WHERE account=? AND env=? AND resource=? AND rule=? AND state='open'",
        key,
    ).fetchone()
    if not row and not f.bad:
        return None
    if not row:
        ref = uuid.uuid4().hex[:16]
        db.execute(
            """INSERT INTO incidents(id,account,env,resource,rule,category,state,detail,opened,updated)
          VALUES(?,?,?,?,?,?,'open',?,?,?)""",
            (ref, *key, f.category, f.detail, now, now),
        )
        kind = "open"
    else:
        ref = row["id"]
        if row["category"] != f.category:
            raise ValueError("conflicting rule")
        if f.bad:
            db.execute(
                "UPDATE incidents SET repeats=repeats+1,updated=?,detail=? WHERE id=?",
                (now, f.detail, ref),
            )
            return None
        db.execute(
            "UPDATE incidents SET state='resolved',updated=?,detail=? WHERE id=?",
            (now, f.detail, ref),
        )
        kind = "resolved"
    audit(db, "monitor", ref, kind, f.detail, now)
    notice(db, ref, kind, f.category)
    return ref


def ingest(store, cfg, account, source, data, now=None):
    now = int(time.time() if now is None else now)
    env = cfg["accounts"][account]["env"]
    policy = cfg.get("rules", {}) | cfg["accounts"][account].get("rules", {})
    today = dt.datetime.fromtimestamp(now, CST).date()
    data = dict(data)
    if (
        not any(
            data.get(k)
            for k in ("checks", "assets", "signals", "security", "usage", "traffic", "audit_events")
        )
        and "balance" not in data
        and "spent" not in data
    ):
        raise ValueError("no observations")
    with store.tx() as db:
        if any(type(data[k]) is not int for k in ("balance", "spent") if k in data):
            raise ValueError("amount must be integer fen")
        if "spent" in data:
            data.pop("previous", None)
            month = dt.datetime.strptime(data["period"], "%Y-%m").date()
            prev = (month - dt.timedelta(days=1)).strftime("%Y-%m")
            row = db.execute(
                "SELECT value FROM history WHERE account=? AND period=?", (account, prev)
            ).fetchone()
            if row:
                data["previous"] = row[0]
            db.execute(
                "INSERT OR REPLACE INTO history VALUES(?,?,?)",
                (account, data["period"], data["spent"]),
            )
        findings = list(evaluate(data, policy, today))
        findings.append(Finding("collector/" + source, "missing", "coverage", False, "采集恢复"))
        refs = [r for f in findings if (r := record(db, account, env, f, now))]
        summary = {
            k: v
            for k, v in data.items()
            if k in ("balance", "spent", "period", "traffic", "previous")
        }
        summary.update(assets=len(data.get("assets", [])), checks=len(findings) - 1)
        summary["security"] = any(f.category == "security" for f in findings)
        summary["advice"] = [f.detail for f in findings if f.category == "optimization"][:5]
        db.execute(
            "INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?,?)",
            (account, source, now, now, "ok", encode(summary)),
        )
    return refs


def missing(store, cfg, account, source, reason, now):
    with store.tx() as db:
        db.execute(
            """INSERT INTO samples VALUES(?,?,?,NULL,?,'{}')
        ON CONFLICT(account,source) DO UPDATE SET checked=excluded.checked,status=excluded.status""",
            (account, source, now, reason),
        )
        record(
            db,
            account,
            cfg["accounts"][account]["env"],
            Finding("collector/" + source, "missing", "coverage", True, reason),
            now,
        )


def sweep(store, cfg, load, now=None):
    now = int(time.time() if now is None else now)
    for account, info in cfg["accounts"].items():
        for source, spec in info.get("sources", {}).items():
            with store.tx() as db:
                row = db.execute(
                    "SELECT * FROM samples WHERE account=? AND source=?", (account, source)
                ).fetchone()
            if row and now - row["checked"] < spec.get("every", 300):
                continue
            try:
                data = load(account, info, spec, now)
                ingest(store, cfg, account, source, data, now)
            except Exception as exc:
                missing(store, cfg, account, source, type(exc).__name__, now)


def stale_sources(store, cfg, now):
    with store.tx() as db:
        lookup = {(r["account"], r["source"]): r for r in db.execute("SELECT * FROM samples")}
    for account, info in cfg["accounts"].items():
        for name, s in info.get("sources", {}).items():
            last = lookup.get((account, name))
            if (
                not last
                or last["status"] != "ok"
                or now - last["success"] > max(60, s.get("every", 300) * 2)
            ):
                yield account, name
