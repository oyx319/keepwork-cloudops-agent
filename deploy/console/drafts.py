"""Local human review of reproducible drafts. No writes to skills, GitHub or the wiki."""

import hashlib
import re
import time
from pathlib import Path

from fastapi import HTTPException

from cloudops.rsi import knowledge
from cloudops.store import encode

from . import work

ROOT = Path("runtime/drafts")
DDL = """
CREATE TABLE IF NOT EXISTS console_draft_reviews (
  seq INTEGER PRIMARY KEY, ref TEXT NOT NULL, at INTEGER NOT NULL, revision TEXT NOT NULL,
  digest TEXT NOT NULL, state TEXT NOT NULL, files TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS draft_reviews_ref ON console_draft_reviews(ref,seq);
"""
LABELS = {"candidate": "保留技能候选", "returned": "退回复盘草案", "pending": "重新审核复盘草案"}
ROWS = """
SELECT incidents.id ref,audit.at,incidents.rule FROM audit
JOIN incidents ON incidents.id=audit.ref WHERE audit.event='rsi_review'
AND incidents.account='local-pc'
"""


def rows(store, ref=None):
    with store.tx() as db:
        cond = " AND incidents.id=?" if ref is not None else ""
        return [
            dict(x)
            for x in db.execute(
                ROWS + cond + " ORDER BY audit.seq DESC LIMIT 50", (ref,) if ref is not None else ()
            )
        ]


def read_files(folder, paths):
    result = {}
    for name in paths:
        path = folder / name
        # The expected filenames are computed by the agent, never taken from the request.
        if (
            not path.resolve().is_relative_to(ROOT.resolve())
            or any(part.is_symlink() for part in [path, *path.parents] if part != ROOT.parent)
            or not path.is_file()
            or path.stat().st_size > 128 * 1024
        ):
            raise ValueError("invalid local file")
        result[name] = path.read_text(encoding="utf8")
    return result


def current_review(db, ref):
    row = db.execute(
        "SELECT seq,at,digest,state FROM console_draft_reviews WHERE ref=? ORDER BY seq DESC LIMIT 1",
        (ref,),
    ).fetchone()
    return dict(row) if row else {"seq": 0, "at": 0, "digest": "", "state": "pending"}


def inspect(store, row, verification):
    ref, rule = row["ref"], row["rule"]
    if not re.fullmatch("[a-f0-9]{16}", ref) or rule not in knowledge.SKILLS:
        raise HTTPException(404, "草案不可用")
    valid = False
    files = {}
    try:
        expected = knowledge.build(store, ref)
        files = read_files(ROOT / ref, expected)
        # build() also replays both controls and verifies the incident has recovered.
        valid = files == expected
    except (ValueError, OSError, LookupError, ArithmeticError, TypeError):
        pass
    digest = hashlib.sha256(encode([files, verification["revision"], valid]).encode()).hexdigest()
    with store.tx() as db:
        review = current_review(db, ref)
    same = digest == review["digest"]
    ready = bool(valid and verification["passed"])
    issue = (
        ""
        if ready
        else "请先通过当前版全量回放"
        if valid
        else "文件不完整、已变化或事件尚未复验。请核对本机草案与当前模板。"
    )
    item = {
        "id": ref,
        "rule": rule,
        "at": row["at"],
        "valid": valid,
        "ready": ready,
        "issue": issue,
        "text": next((v for k, v in files.items() if k.startswith("docs/")), "") if valid else "",
        "skill": files.get(f"skills/{rule}/SKILL.md", "") if valid else "",
        "digest": digest,
        "version": review["seq"],
        "reviewed": review["at"] if same else 0,
        "state": review["state"] if same else "pending",
        "changed": bool(review["seq"] and not same),
    }
    return item, files


def listing(store, verification):
    return [inspect(store, row, verification)[0] for row in rows(store)]


def decide(store, ref, payload, verification):
    if (
        set(payload) != {"version", "digest", "state"}
        or type(payload.get("version")) is not int
        or not isinstance(payload.get("state"), str)
        or payload["state"] not in LABELS
    ):
        raise HTTPException(400, "请选择草案审核操作")
    row = rows(store, ref)
    if not row:
        raise HTTPException(404, "草案不存在")
    item, files = inspect(store, row[0], verification)
    state = payload["state"]
    if item["digest"] != payload["digest"] or item["version"] != payload["version"]:
        raise HTTPException(409, "草案或审核记录已更新，请刷新")
    if (state == "pending") == (item["state"] == "pending"):
        raise HTTPException(409, "该草案的审核状态已变化")
    if state == "candidate" and not item["ready"]:
        raise HTTPException(409, item["issue"])
    now = int(time.time())
    with store.tx() as db:
        if current_review(db, ref)["seq"] != payload["version"]:
            raise HTTPException(409, "其他窗口已审核，请刷新")
        if state == "candidate":
            regression = db.execute(
                "SELECT seq FROM console_regressions ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            incident = db.execute(
                "SELECT state FROM incidents WHERE id=? AND account='local-pc'", (ref,)
            ).fetchone()
            if (
                not regression
                or regression[0] != verification["history"][0]["seq"]
                or not incident
                or incident[0] != "resolved"
                or db.execute(
                    "SELECT 1 FROM actions WHERE incident=? AND state IN ('unknown','submitted','running')",
                    (ref,),
                ).fetchone()
            ):
                raise HTTPException(409, "复测或回放状态已变化，请重新检查")
        db.execute(
            "INSERT INTO console_draft_reviews(ref,at,revision,digest,state,files) VALUES(?,?,?,?,?,?)",
            (
                ref,
                now,
                verification["revision"],
                item["digest"],
                state,
                encode(files) if state == "candidate" else "{}",
            ),
        )
        work.log(db, LABELS[state], ref=ref)
    return {"ok": True, "state": state}
