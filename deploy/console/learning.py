"""Run deterministic rule controls and export only verified catalog metadata."""

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, Request

from cloudops.agents import rules
from cloudops.agents.engine import CST
from cloudops.rsi import knowledge
from cloudops.store import encode

from . import advisor, costbook, drafts, governance, work
from .catalog import CATALOG, SCHEMA, catalog_version

DDL = """
CREATE TABLE IF NOT EXISTS console_regressions(
  seq INTEGER PRIMARY KEY, at INTEGER NOT NULL, revision TEXT NOT NULL,
  passed INTEGER NOT NULL, total INTEGER NOT NULL, report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS console_sync(
  revision TEXT PRIMARY KEY, at INTEGER NOT NULL, receipt TEXT NOT NULL
);
"""
ROOT = Path("skills")


def setup(store):
    with store.tx() as db:
        db.executescript(DDL + drafts.DDL)


def code_version():
    paths = [Path(m.__file__) for m in (knowledge, rules, governance, advisor, costbook, drafts)]
    paths.append(Path(__file__))
    return [hashlib.sha256(path.read_text(encoding="utf8").encode()).hexdigest() for path in paths]


CODE = code_version()


def guide(rule):
    try:
        return (ROOT / rule / "SKILL.md").read_text(encoding="utf8")
    except (UnicodeError, OSError):
        return ""


def revision():
    h = encode([CODE, SCHEMA, catalog_version(), {r: guide(r) for r in CATALOG}])
    return hashlib.sha256(h.encode()).hexdigest()


def extra_controls():
    # Exercise the very same joins and lifecycle/rightsizing rules as the live collector.
    dates = ["2029-11", "2029-12", "2030-01"]
    now = datetime(2030, 1, 1, 10, tzinfo=CST)
    exp = "2030-01-02 00:00"
    cases = [
        ("expiry", "独立手动", {"renew": "MANUAL_RENEW", "expire": exp}, "CVM", "到期", 3),
        ("expiry", "自动扣款", {"renew": "AUTO_RENEW", "expire": exp}, "CVM", "到期", 2),
        ("expiry", "随主机", {"expire": exp, "parent": "host"}, "CBS", "关联", 1),
        ("alert", "快照保留", {"expire": exp}, "快照", "备份", 1),
        ("idle", "峰值保留", {"state": "RUNNING", "cpu": {"p95": 6, "peak": 76}}, "CVM", "", 0),
        ("idle", "低负载", {"state": "RUNNING", "cpu": {"p95": 6, "peak": 17}}, "CVM", "优化", 2),
        ("capacity", "样本缺失", {"state": "RUNNING"}, "CVM", "核验", 1),
        ("idle", "峰值边界", {"state": "RUNNING", "cpu": {"p95": 10, "peak": 30}}, "CVM", "", 0),
        ("expiry", "今日已到期", {"expire": "2030-01-01 09:59"}, "CVM", "到期", 3),
        ("expiry", "第七天", {"expire": "2030-01-08 12:00"}, "CVM", "到期", 3),
        ("expiry", "第八天", {"expire": "2030-01-09 12:00"}, "CVM", "到期", 2),
        ("expiry", "第三十天", {"expire": "2030-01-31 12:00"}, "CVM", "到期", 2),
        ("expiry", "超过三十天", {"expire": "2030-02-01 12:00"}, "CVM", "", 0),
        (
            "capacity",
            "持续高峰",
            {"state": "RUNNING", "cpu": {"p95": 95, "peak": 96}},
            "CVM",
            "性能",
            2,
        ),
    ]
    for rule, label, fields, source, kind, level in cases:
        fixture = dict(code="p_cvm", ref="fixture", source=source, **fields)
        inventory = {"sources": {source: [fixture]}, "failures": {}}
        a = governance.identify({}, inventory, dates, now)["assets"][0]
        result = (a["warnings"] or [{}])[0].get("kind", "")
        yield rule, label, (result, a["level"]) == (kind, level)

    for amount, stale, expected, label in [
        (20000, False, True, "可比账期"),
        (20000, True, False, "过期账期"),
        (19999, False, False, "金额边界"),
    ]:
        history = {
            m: {"total": v, "lines": [["服务", "group", "计费项", v, ""]]}
            for m, v in zip(dates, [10000, amount], strict=False)
        }
        history[dates[0]]["stale"] = stale
        asset = governance.identify(history, {}, dates, now, provider="volc")["assets"][0]
        yield "trend", label, any(w["kind"] == "费用" for w in asset["warnings"]) == expected
    yield (
        "alert",
        "计费分组",
        asset["coverage"] == "finance" and asset["level"] == 1 and not asset.get("state"),
    )

    month = dates[-1]
    accounts = {
        n: {
            "history": {month: {"total": 100, "at": int(now.timestamp())}},
            "assets": [asset],
            "enabled": True,
        }
        for n in work.ACCOUNTS
    }
    data = {
        "accounts": accounts,
        "months": dates,
        "budgets": {
            "plans": {"default": {"warning": 80, "limits": {"company": 500, "xiong1": 125}}}
        },
    }
    yield "budget", "公司与账号独立", advisor.evidence(data)["facts"]["风险类别"].get("预算") == 2
    a = accounts["xiong2"]
    a["history"][month]["at"] = int(now.timestamp()) - 8000
    a["history"] = costbook.dated_history(a["history"], dates, now)
    facts = advisor.evidence(data)["facts"]
    yield (
        "budget",
        "过期账号不参与合计",
        facts["风险类别"].get("预算") == 1 and facts["未取得本月有效账单的账号"] == 1,
    )


def verify(store):
    digest = revision()
    rows = {}
    if set(knowledge.SKILLS) != set(CATALOG) or code_version() != CODE:
        raise HTTPException(409, "规则版本已变更，请重启应用再回放")
    for rule in CATALOG:
        text = guide(rule)
        reasons = []
        if (
            not text.startswith("---\nname: " + rule.replace("_", "-") + "\n")
            or "description:" not in text
        ):
            reasons.append("技能文档需补全")
        ok = False
        try:
            samples = knowledge.vectors(rule)
            knowledge.replay(rule, samples)
            ok = True
        except (ValueError, TypeError, IndexError, KeyError, ArithmeticError):
            reasons.append("基础正反样本未通过")
        rows[rule] = {"passed": 2 if ok else 0, "total": 2, "issues": reasons}
    for rule, label, ok in extra_controls():
        rows[rule]["total"] += 1
        if ok:
            rows[rule]["passed"] += 1
        else:
            rows[rule]["issues"].append(label + "未通过")
    if digest != revision():
        raise HTTPException(409, "技能在回放期间发生变化，请重试")
    passed, total = (sum(r[k] for r in rows.values()) for k in ("passed", "total"))
    good = all(not r["issues"] for r in rows.values()) and passed == total
    with store.tx() as db:
        db.execute(
            "INSERT INTO console_regressions(at,revision,passed,total,report) VALUES (?,?,?,?,?)",
            (int(time.time()), digest, passed, total, encode(rows)),
        )
        work.log(db, "全量回放通过" if good else "回放未通过", ref=digest[:12])
    return status(store)


def status(store):
    digest = revision()
    with store.tx() as db:
        history = [
            dict(r)
            for r in db.execute(
                "SELECT seq,at,revision,passed,total FROM console_regressions ORDER BY seq DESC LIMIT 8"
            )
        ]
        row = db.execute("SELECT * FROM console_regressions ORDER BY seq DESC LIMIT 1").fetchone()
        receipt = db.execute("SELECT at FROM console_sync WHERE revision=?", (digest,)).fetchone()
        reviewed = db.execute("SELECT COALESCE(MAX(seq),0) FROM console_draft_reviews").fetchone()[
            0
        ]
    valid = bool(row and row["revision"] == digest and CODE == code_version())
    details = json.loads(row["report"]) if valid else {}
    good = (
        valid and row["total"] == row["passed"] and not any(v["issues"] for v in details.values())
    )
    return {
        "revision": digest,
        "history": history,
        "current": valid,
        "passed": good,
        "details": details,
        "review_version": reviewed,
        "synced": receipt["at"] if good and receipt else 0,
    }


def packet(store):
    state = status(store)
    if not state["passed"]:
        raise HTTPException(409, "请先通过当前版本全量回放")
    return {
        "schema": SCHEMA,
        "catalog": catalog_version(),
        "revision": state["revision"],
        "checks": {k: v["total"] for k, v in state["details"].items()},
    }


def confirm(store, payload):
    candidate = packet(store)
    fingerprint = hashlib.sha256(encode(candidate).encode()).hexdigest()
    if payload != {"revision": candidate["revision"], "receipt": fingerprint}:
        raise HTTPException(409, "请同步最新模板")
    with store.tx() as db:
        if db.execute(
            "INSERT OR IGNORE INTO console_sync VALUES(?,?,?)",
            (candidate["revision"], int(time.time()), fingerprint),
        ).rowcount:
            work.log(db, "个人知识库已回执", ref=candidate["revision"][:12])
    return {"ok": True}


def attach(app):
    @app.post("/console/learning/drafts/{ref}")
    async def review(ref: str, request: Request):
        payload = await work.body(request)
        store = app.state.store
        return drafts.decide(store, ref, payload, status(store))

    @app.get("/console/learning")
    def latest(request: Request):
        work.require_local(request)
        return status(app.state.store)

    @app.post("/console/learning/verify")
    def run(request: Request):
        work.require_local(request)
        return verify(app.state.store)

    @app.get("/console/learning/packet")
    def export(request: Request):
        work.require_local(request)
        return packet(app.state.store)

    @app.post("/console/learning/receipt")
    async def acknowledge(request: Request):
        return confirm(app.state.store, await work.body(request))
