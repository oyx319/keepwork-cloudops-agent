import asyncio
import json
import time
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from cloudops.agents.engine import ingest, stale_sources, sweep
from cloudops.app import app
from cloudops.integrations.diagnose import diagnose
from cloudops.integrations.ding import command
from cloudops.rsi.knowledge import REPO, SKILLS, GitHub, build, improve, replay, vectors


@pytest.mark.parametrize("rule", list(SKILLS))
def test_playbooks(rule):
    cases = vectors(rule)
    replay(rule, cases)
    cases[0]["expected"] = False
    with pytest.raises(ValueError):
        replay(rule, cases)


@pytest.mark.parametrize("path", list(Path("tests/replays").glob("*.json")))
def test_published(path):
    replay(path.name.split("-")[0], json.loads(path.read_text()))


def test_gaps_and_failure(db, cfg):
    now = int(time.time())

    def collect(name, info, spec, t):
        if name == "xiong1":
            raise TimeoutError
        return {"balance": 90000}

    sweep(db, cfg, collect, now)
    assert {a for a, s in stale_sources(db, cfg, now)} == {"xiong1"}
    assert {a for a, s in stale_sources(db, cfg, now + 50000)} == set(cfg["accounts"])
    sweep(db, cfg, lambda *_: {"balance": 20000}, now + 86400)
    assert not list(stale_sources(db, cfg, now + 86400))


def test_coverage_and_history(cfg, db):
    ingest(db, cfg, "volc", "bill", {"period": "2026-01", "spent": 100})
    ingest(db, cfg, "volc", "bill", {"period": "2026-02", "spent": 200})
    ingest(
        db,
        cfg,
        "volc",
        "security",
        {"security": [{"kind": "login", "resource": "iam", "risk": True}]},
    )
    ingest(
        db, cfg, "volc", "cpu", {"usage": [{"resource": "node", "interval": 300, "percent": [2]}]}
    )
    with db.tx() as conn:
        assert {r[0] for r in conn.execute("SELECT rule FROM incidents")} == {
            "trend",
            "login",
            "insufficient",
        }
    assert "login" not in command(db, cfg, "example-finance", "事件")
    assert "trend" in command(db, cfg, "example-finance", "事件")
    assert "login" in command(db, cfg, "example-ops", "事件")


def test_standby(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr("cloudops.app.settings", lambda: cfg)

    async def check():
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://local"
            ) as client,
        ):
            assert (await client.get("/healthz")).json() == {
                "monitoring": False,
                "status": "standby",
            }
            assert (await client.post("/approve")).status_code == 404

    asyncio.run(check())


def test_fallback(db, cfg, sample):
    sample()
    cfg["model"] = {"url": "https://model.invalid", "token": "NO_SUCH_KEY", "name": "test"}
    diagnose(db, cfg)
    assert "暂不可用" in command(db, cfg, "example-ops", "事件")


def test_draft(db, cfg, sample, tmp_path):
    ref = sample()[0]
    with pytest.raises(ValueError):
        build(db, ref)
    sample(20)
    files = build(db, ref)
    assert len(files) == 3 and "qiniu" not in str(files) and ref not in str(files)
    improve(db, cfg)
    assert len(list((tmp_path / "drafts").rglob("*.md"))) == 2
    assert "rsi_review" in command(db, cfg, "example-admin", "改进")


def test_github(db, cfg, sample, monkeypatch, tmp_path):
    sample()[0]
    sample(20)
    monkeypatch.setenv("RELEASE_SHA", "1234")
    gh = GitHub(Mock())
    gh.request = Mock(
        side_effect=[
            {"full_name": REPO, "private": True, "visibility": "private"},
            {"object": {"sha": "1234"}},
            {"tree": {"sha": "base"}},
            {"sha": "t"},
            {"sha": "c"},
            {},
            {"number": 9},
        ]
    )
    cfg["publish_pr"] = True
    improve(db, cfg, gh)
    improve(db, cfg, gh)
    assert gh.request.call_count == 7
    assert "rsi_pr" in command(db, cfg, "example-admin", "改进")
    pr = {
        "merged": True,
        "base": {"ref": "main"},
        "merge_commit_sha": "1234",
        "head": {"sha": "abc", "ref": "rsi/" + "a" * 16},
    }
    approval = {"user": {"login": "reviewer"}, "commit_id": "abc", "state": "APPROVED"}
    gh.request = Mock(side_effect=[pr, [], pr, [approval]])
    with pytest.raises(PermissionError):
        gh.export(9, ["reviewer"], tmp_path)
    result = gh.export(9, ["reviewer"], tmp_path)
    assert "/blob/1234/" in result.read_text(encoding="utf8")


@pytest.mark.parametrize(
    "target",
    [
        {"full_name": REPO, "private": False, "visibility": "public"},
        {"full_name": REPO, "private": True, "visibility": "internal"},
        {"full_name": "other/repo", "private": True, "visibility": "private"},
        {},
    ],
)
def test_local_rsi_never_writes_to_public_repo(target):
    gh = GitHub(Mock())
    gh.request = Mock(return_value=target)
    with pytest.raises(PermissionError):
        gh.propose("synthetic", {"file": "not public"})
    assert gh.request.call_count == 1 and gh.request.call_args.args[0] == "GET"
