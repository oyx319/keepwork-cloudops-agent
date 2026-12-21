"""One action per incident. Never retry a write with an unknown outcome."""

import datetime as dt
import json
import time
import uuid

from cloudops.policies.access import require
from cloudops.store import audit, encode, notice, one


def month(now):
    return dt.datetime.fromtimestamp(now, dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m")


def needs_finance(db, cfg, a):
    if not a["cost"]:
        return False
    budget = cfg.get("budget", {})
    local = budget.get("accounts", {}).get(a["account"], {})
    limits = (local.get("single"), local.get("monthly"), budget.get("monthly"))
    if any(type(x) is not int or x < 0 for x in limits):
        return True
    amounts = db.execute(
        """SELECT COALESCE(SUM(cost),0),COALESCE(SUM(CASE WHEN account=? THEN cost ELSE 0 END),0)
     FROM actions WHERE month=? AND state IN ('ready','running','unknown','submitted','done')""",
        (a["account"], a["month"]),
    ).fetchone()
    cost = a["cost"]
    return cost > limits[0] or amounts[1] + cost > limits[1] or amounts[0] + cost > limits[2]


def change(db, a, state, actor, now, result=""):
    db.execute("UPDATE actions SET state=?,result=? WHERE id=?", (state, result, a["id"]))
    audit(db, actor, a["id"], state, result, now)
    notice(db, a["id"], state, "action")
    return state


def valid(db, cfg, a, now):
    inc = one(db, "incidents", a["incident"])
    target = cfg.get("allow", {}).get(inc["resource"])
    if a["deadline"] <= now or month(now) != a["month"]:
        return "expired"
    bound = dict(target or {}, live=cfg.get("live_actions", False))
    if inc["state"] != "open" or encode(bound) != a["plan"]:
        return "cancelled"
    if now - inc["updated"] > cfg.get("max_evidence_age", 600):
        return "expired"
    if cfg["accounts"][a["account"]]["env"] != inc["env"]:
        return "cancelled"
    return ""


class Approvals:
    def __init__(self, store, cfg, clock=time.time):
        self.store, self.cfg, self.clock = store, cfg, clock

    def propose(self, actor, ref):
        now = int(self.clock())
        with self.store.tx() as db:
            inc = one(db, "incidents", ref)
            require(self.cfg, actor, inc["account"], "ops")
            plan = self.cfg.get("allow", {}).get(inc["resource"])
            if (
                not plan
                or inc["state"] != "open"
                or any(plan.get(k) != inc[k] for k in ("account", "env", "rule"))
            ):
                raise PermissionError("no matching runbook")
            if plan["route"] not in {"bridge", "qiniu_refresh"}:
                raise ValueError("route")
            if plan["route"] == "bridge" and (
                inc["rule"] != "keep" or plan["target"]["incident_id"] != inc["resource"]
            ):
                raise PermissionError("bridge incident mismatch")
            if plan["route"] == "qiniu_refresh" and (
                inc["rule"] != "http"
                or not any(
                    s.get("type") == "http"
                    and s.get("resource") == inc["resource"]
                    and s["url"] == plan["target"]["url"]
                    for s in self.cfg["accounts"][inc["account"]]["sources"].values()
                )
            ):
                raise PermissionError("probe mismatch")
            prices = [plan.get(k) for k in ("once_fen", "monthly_fen")]
            if any(type(v) is not int or v < 0 for v in prices):
                raise ValueError("verified quote required")
            aid = uuid.uuid4().hex[:16]
            db.execute(
                "INSERT INTO actions(id,incident,account,plan,cost,month,state,deadline) VALUES(?,?,?,?,?,?,?,?)",
                (
                    aid,
                    ref,
                    inc["account"],
                    encode(dict(plan, live=self.cfg.get("live_actions", False))),
                    sum(prices),
                    month(now),
                    "ops",
                    now + self.cfg.get("ttl", 1800),
                ),
            )
            audit(db, actor, aid, "proposed", ref, now)
            notice(db, aid, "ops", "action")
            return aid

    def decide(self, actor, aid, approve):
        now = int(self.clock())
        with self.store.tx() as db:
            a = one(db, "actions", aid)
            require(self.cfg, actor, a["account"], "ops", "finance")
            if a["state"] not in {"ops", "finance"}:
                return a["state"]
            require(self.cfg, actor, a["account"], a["state"])
            reason = valid(db, self.cfg, a, now)
            if reason:
                return change(db, a, reason, "system", now)
            if not approve:
                return change(db, a, "rejected", actor, now)
            if a["state"] == "ops":
                db.execute("UPDATE actions SET operator=? WHERE id=?", (actor, aid))
                state = "finance" if needs_finance(db, self.cfg, a) else "ready"
            else:
                if actor == a["operator"]:
                    raise PermissionError("independent approval required")
                db.execute("UPDATE actions SET finance=? WHERE id=?", (actor, aid))
                state = "ready"
            return change(db, a, state, actor, now)

    def maintain(self, restart=False):
        now = int(self.clock())
        with self.store.tx() as db:
            for a in db.execute(
                "SELECT * FROM actions WHERE state IN ('ops','finance','ready','running')"
            ).fetchall():
                if a["state"] == "running":
                    if restart:
                        change(db, a, "unknown", "recovery", now)
                    continue
                reason = valid(db, self.cfg, a, now)
                if reason:
                    change(db, a, reason, "system", now)

    def dispatch(self, aid, send):
        now = int(self.clock())
        with self.store.tx() as db:
            a = one(db, "actions", aid)
            if a["state"] != "ready":
                return a["state"]
            reason = valid(db, self.cfg, a, now)
            if reason:
                return change(db, a, reason, "system", now)
            require(self.cfg, a["operator"], a["account"], "ops")
            if a["finance"]:
                require(self.cfg, a["finance"], a["account"], "finance")
            else:
                db.execute("UPDATE actions SET state='checking' WHERE id=?", (aid,))
                if needs_finance(db, self.cfg, a):
                    return change(db, a, "finance", "system", now)
            plan = json.loads(a["plan"])
            change(db, a, "running", "worker", now)
        try:
            result = send(a, plan)
            state = "submitted" if result else "unknown"
        except Precondition:
            result, state = "blocked before delivery", "cancelled"
        except Exception:
            result, state = "check task and resource manually", "unknown"
        with self.store.tx() as db:
            return change(db, a, state, "worker", int(self.clock()), str(result)[:120])

    def reconcile(self, actor, aid, success, evidence):
        if not evidence.strip():
            raise ValueError("evidence required")
        with self.store.tx() as db:
            a = one(db, "actions", aid)
            require(self.cfg, actor, a["account"], "ops")
            if a["state"] not in {"submitted", "unknown"}:
                raise ValueError("not reconcilable")
            if success and one(db, "incidents", a["incident"])["state"] != "resolved":
                raise ValueError("successful recheck required")
            if not success:
                require(self.cfg, actor, a["account"])
            return change(
                db, a, "done" if success else "failed", actor, int(self.clock()), evidence[:120]
            )


class Precondition(Exception):
    """Only for a failure before a write could have reached the provider."""
