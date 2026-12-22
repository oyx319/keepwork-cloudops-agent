import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from cloudops.store import Store
from deploy import sync_brain as brain

from . import learning, work


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "data.db")
    work.setup(db)
    learning.setup(db)
    return db


def test_learning_replay_and_receipts(store, monkeypatch):
    with pytest.raises(HTTPException):
        learning.packet(store)
    checked = learning.verify(store)
    assert checked["passed"] and len(checked["details"]) == 10
    assert checked["history"][0]["passed"] >= 28
    packet = learning.packet(store)
    assert set(packet) == {"revision", "checks", "schema", "catalog"} and "身份" not in json.dumps(
        packet
    )
    with pytest.raises(HTTPException):
        learning.confirm(store, {"receipt": "fake"})
    learning.confirm(store, brain.receipt(packet))
    learning.confirm(store, brain.receipt(packet))
    assert learning.status(store)["synced"] > 0
    assert len(work.snapshot(store)["history"]) == 2
    real = learning.guide
    monkeypatch.setattr(learning, "guide", lambda rule: "invalid" if rule == "http" else real(rule))
    assert not learning.status(store)["synced"]
    with pytest.raises(HTTPException):
        learning.packet(store)
    assert not learning.verify(store)["passed"]


def test_failed_replay_blocks_workflow(store, monkeypatch):
    def bad(rule, cases):
        if rule == "expiry":
            raise ValueError("private details")

    monkeypatch.setattr(learning.knowledge, "replay", bad)
    state = learning.verify(store)
    assert not state["passed"] and "private" not in json.dumps(state)
    with pytest.raises(HTTPException):
        learning.packet(store)


def wiki(root):
    (root / "_wiki/projects").mkdir(parents=True)
    (root / brain.INDEX).write_bytes(
        b"Intro\n- [[operations-runbook-catalog]] already here\r\nMy edits\r\n"
    )
    (root / brain.LOG).write_bytes(b"old log\r\nmy unfinished notes\n")
    return root


def test_safe_sync(tmp_path, store):
    learning.verify(store)
    packet = learning.packet(store)
    root = wiki(tmp_path / "personal")
    changes = brain.update(root, packet)
    assert len(changes) == 3 and not (root / brain.PAGE).exists()
    assert changes == brain.update(root, packet, True)
    assert not brain.update(root, packet, True)
    assert (root / brain.LOG).read_bytes().startswith(b"old log\r\nmy unfinished notes\n")
    assert (root / brain.INDEX).read_bytes().endswith(b"My edits\r\n")
    assert (root / brain.INDEX).read_text(encoding="utf8").count(brain.LINK) == 1
    page = root / brain.PAGE
    page.write_text(page.read_text(encoding="utf8") + "\nprivate notes", encoding="utf8")
    revision = "b" * 64
    newer = {**packet, "revision": revision}
    assert brain.update(root, newer, True) == [brain.PAGE, brain.LOG]
    assert page.read_text(encoding="utf8").endswith("private notes")
    assert (root / brain.LOG).read_text(encoding="utf8").count("ingest") == 2


def test_reject_unmanaged_and_unsafe_data(tmp_path, store):
    learning.verify(store)
    packet = learning.packet(store)
    root = wiki(tmp_path / "personal")
    for addition in (
        {"extra": "anything"},
        {"checks": {"http": "not a number"}},
        {"revision": "<bad>"},
        {"catalog": "old"},
    ):
        with pytest.raises(ValueError):
            brain.update(root, packet | addition, True)
    page = Path(root, brain.PAGE)
    before = brain.project(None, packet, "2030-01-01").replace(
        "type: project", "type: project\nsynced_from: elsewhere"
    )
    page.write_text(before, encoding="utf8")
    with pytest.raises(ValueError):
        brain.update(root, packet, True)
    assert page.read_text(encoding="utf8") == before
    assert (root / brain.LOG).read_bytes() == b"old log\r\nmy unfinished notes\n"
