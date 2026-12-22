"""A local decision is bound to file contents, the verification run and event state."""

import json

import pytest
from fastapi import HTTPException

from cloudops.rsi.knowledge import improve
from cloudops.store import Store

from . import drafts, learning, work

REF = "ba" * 8


@pytest.fixture
def db(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    work.setup(store)
    learning.setup(store)
    with store.tx() as conn:
        conn.execute(
            """INSERT INTO incidents(id,account,env,resource,rule,category,state,detail,opened,updated)
            VALUES(?, 'local-pc','lab','private-resource','http','health','resolved','private-log',0,120)""",
            (REF,),
        )
    monkeypatch.setattr(drafts, "ROOT", tmp_path / "drafts")
    improve(store, {"runtime": tmp_path})
    return store


def view(store):
    return drafts.listing(store, learning.status(store))[0]


def post(store, item, state):
    return drafts.decide(
        store,
        REF,
        {"version": item["version"], "digest": item["digest"], "state": state},
        learning.status(store),
    )


def test_preserve_then_reopen_no_publication(db):
    before = view(db)
    assert before["valid"] and not before["ready"]
    with pytest.raises(HTTPException):
        post(db, before, "candidate")
    assert learning.verify(db)["history"][0]["total"] >= 40
    candidate = view(db)
    assert candidate["ready"] and "private" not in str(candidate)
    assert post(db, candidate, "candidate")["ok"]
    with pytest.raises(HTTPException):
        post(db, candidate, "returned")
    stored = view(db)
    assert stored["state"] == "candidate"
    with pytest.raises(HTTPException):
        post(db, stored, "returned")
    post(db, stored, "pending")
    post(db, view(db), "returned")
    assert view(db)["state"] == "returned"
    with db.tx() as conn:
        files = conn.execute(
            "SELECT files FROM console_draft_reviews WHERE state='candidate'"
        ).fetchone()[0]
        assert len(json.loads(files)) == 3 and "private" not in files
        assert not conn.execute("SELECT * FROM actions").fetchone()
        assert not conn.execute("SELECT * FROM notices").fetchone()
    assert REF not in str(learning.packet(db))
    assert len(work.snapshot(db)["history"]) == 4


def test_changed_text_and_incomplete_controls_cannot_be_accepted(db):
    learning.verify(db)
    current = view(db)
    post(db, current, "candidate")
    report = next((drafts.ROOT / REF / "docs/cases").glob("*.md"))
    report.write_text("private edits", encoding="utf8")
    changed = view(db)
    assert not changed["ready"] and changed["changed"] and "private edits" not in str(changed)
    for stale in [current, changed]:
        with pytest.raises(HTTPException):
            post(db, stale, "candidate")
    post(db, changed, "returned")


def test_only_eligible_local_draft_and_current_revision_can_be_reviewed(db):
    first = learning.verify(db)
    current = view(db)
    payload = {"digest": current["digest"], "state": "candidate", "version": 0}
    learning.verify(db)
    with pytest.raises(HTTPException):
        drafts.decide(db, REF, payload, first)
    for invalid in [
        {"version": False},
        {"state": "publish"},
        {"extra": "test"},
        {"digest": "stale"},
    ]:
        with pytest.raises(HTTPException):
            drafts.decide(db, REF, {**payload, **invalid}, learning.status(db))
    with db.tx() as conn:
        conn.execute("UPDATE incidents SET account='another-account'")
    with pytest.raises(HTTPException):
        post(db, current, "candidate")
    assert not drafts.listing(db, learning.status(db))
