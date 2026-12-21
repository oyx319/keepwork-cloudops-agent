import pytest

from cloudops.__main__ import demo
from cloudops.agents.engine import ingest
from cloudops.app import validate
from cloudops.integrations.ding import command
from cloudops.workflows.approval import Approvals


@pytest.mark.parametrize(
    "bad", [{"live_actions": "false"}, {"monitor": 1}, {"live_actions": True}, {"dingtalk": True}]
)
def test_guard(cfg, bad):
    validate(cfg)
    with pytest.raises(ValueError):
        validate(cfg | bad)


def test_audit_detection(db, cfg):
    feed = {
        "audit_events": [
            {"kind": "login", "resource": "r", "failures": 6, "unrecognized_location": False},
            {"kind": "privilege", "resource": "u", "admin_grant": True, "approved": False},
        ]
    }
    assert len(ingest(db, cfg, "qiniu", "audit", feed)) == 2
    assert "privilege" in command(db, cfg, "example-ops", "事件")
    assert "privilege" not in command(db, cfg, "example-viewer", "事件")
    assert "audit" not in command(db, cfg, "example-viewer", "概览")
    feed["audit_events"][0]["failures"] = 0
    feed["audit_events"][1]["approved"] = True
    assert len(ingest(db, cfg, "qiniu", "audit", feed)) == 2


def test_approval_from_sandbox_never_goes_live(db, cfg, sample):
    flow = Approvals(db, cfg)
    aid = flow.propose("example-ops", sample()[0])
    assert flow.decide("example-ops", aid, True) == "ready"
    cfg["live_actions"] = True
    assert flow.dispatch(aid, lambda *_: pytest.fail("not authorized")) == "cancelled"


def test_probe_binding(db, cfg, sample):
    cfg["allow"]["app.js"]["target"]["url"] = "https://edge.example.invalid/not-original"
    with pytest.raises(PermissionError):
        Approvals(db, cfg).propose("example-ops", sample()[0])


def test_demo(capsys):
    demo()
    assert "rsi_review" in capsys.readouterr().out
