import json
from dataclasses import replace

import pytest

from cloudops.alerts.__main__ import has_model
from cloudops.alerts.journal import Journal, status
from cloudops.alerts.signals import Signal
from cloudops.alerts.transport import RemoteError
from cloudops.alerts.worker import Worker
from deploy.alert_manifest import resources

T = 1800000000


def firing(key="a", source="am", start=T + 5):
    return Signal(
        source,
        key,
        start,
        start,
        "firing",
        "workload",
        "ContainerUnhealthy",
        "api",
        2,
        {"namespace": "prod", "pod": "api-one", "container": "api"} if source == "am" else {},
        source == "am",
        link="handle" if source == "keep" else "",
    )


class Fake:
    urls = {"keep": "internal", "bridge": "internal"}

    def __init__(self):
        self.alerts = []
        self.kept = []
        self.messages = []
        self.actions = {}
        self.condition = 1
        self.problem = None
        self.down = False
        self.model_calls = 0

    def check_delivery(self):
        return True

    def am(self, now):
        if self.down:
            raise OSError("unavailable")
        self.now = now
        return self.alerts

    def keep(self, now, since):
        return self.kept

    def tasks(self):
        return self.actions

    def send(self, heading, body):
        if self.problem:
            raise RemoteError(self.problem)
        self.messages.append((heading, body))

    def query(self, service, expr):
        if self.condition is None:
            return []
        n = self.now if "timestamp" in expr else (0 if "increase" in expr else self.condition)
        return [{"value": [self.now, n]}]


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "state.sqlite"
    db = Journal(path)
    api = Fake()
    worker = Worker(api, db, live=True, escalate_after=120)
    yield api, worker, db, path
    db.db.close()


def test_no_backfill_muted_and_restart(setup):
    api, w, j, path = setup
    initial = firing(start=T - 100)
    api.alerts = [initial]
    api.kept = [firing("k", "keep", T - 100)]
    w.tick(T)
    w.tick(T + 30)
    api.alerts = []
    w.tick(T + 60)
    w.tick(T + 90)
    api.alerts = [initial, replace(firing("mute"), status="muted")]
    api.kept.append(replace(firing("k2", "keep"), start=T - 100))
    w.tick(T + 120)
    assert not api.messages
    api.alerts = [firing("c", start=T + 121)]
    w.tick(T + 150)
    assert len(api.messages) == 1
    j.db.close()
    restored = Journal(path)
    Worker(api, restored, live=True).tick(T + 180)
    assert len(api.messages) == 1
    assert status(path)["messages"] == {"sent": 1}
    restored.db.close()


def test_analysis_and_verified_recovery_with_gap(setup):
    api, w, j, path = setup
    w.tick(T)
    api.alerts = [firing(), firing()]
    w.tick(T + 30)
    api.alerts = []
    w.tick(T + 60)
    api.down = True
    w.tick(T + 80)
    api.down = False
    w.tick(T + 100)
    assert len(api.messages) == 1
    w.tick(T + 130)
    assert len(api.messages) == 2
    first, second = api.messages
    assert "分析报告" in first[0] and "已恢复" in second[0]
    assert "连续两次" in second[1]
    assert j.cases("am")["a"].ref in first[1] and j.cases("am")["a"].ref in second[1]
    api.alerts = [firing(start=T + 145)]
    w.tick(T + 150)
    assert "分析报告" in api.messages[-1][0] and len(api.messages) == 3


def test_no_samples_or_still_unready_requires_human(setup):
    api, w, _, _ = setup
    w.tick(T)
    api.alerts = [firing()]
    w.tick(T + 30)
    api.condition = None
    api.alerts = []
    for n in (60, 90, 120, 150, 180):
        w.tick(T + n)
    assert len(api.messages) == 2 and "恢复证据不足" in api.messages[-1][1]
    api.condition = 0
    w.tick(T + 210)
    w.tick(T + 240)
    assert len(api.messages) == 2
    api.condition = 1
    w.tick(T + 270)
    w.tick(T + 300)
    assert "已恢复" in api.messages[-1][0]


def test_keep_requires_explicit_recovery_not_absence_or_executor_success(setup):
    api, w, _, _ = setup
    w.tick(T)
    k = firing("k", "keep")
    api.kept = [k]
    w.tick(T + 30)
    api.kept = []
    api.actions = {"handle": (T - 900, T + 40, "failed")}
    w.tick(T + 60)
    assert len(api.messages) == 1
    api.actions = {"handle": (T + 10, T + 80, "success")}
    w.tick(T + 90)
    w.tick(T + 120)
    assert len(api.messages) == 2 and "执行器回报成功" in api.messages[-1][1]
    w.tick(T + 160)
    assert "处理结果" in api.messages[-1][0]
    assert all("已恢复" not in msg[0] for msg in api.messages)
    api.kept = [replace(k, status="resolved", seen=T + 170)]
    w.tick(T + 180)
    api.kept = []
    w.tick(T + 210)
    assert "已恢复" not in api.messages[-1][0]
    api.kept = [replace(k, status="resolved", seen=T + 170)]
    w.tick(T + 240)
    w.tick(T + 270)
    assert "已恢复" in api.messages[-1][0]


@pytest.mark.parametrize(
    ("issue", "state"),
    [("ding_310000", "blocked"), ("transport", "unknown"), ("HTTP_429", "pending")],
)
def test_delivery_failures_are_not_success(setup, issue, state):
    api, w, j, path = setup
    w.tick(T)
    api.alerts = [firing()]
    api.problem = issue
    w.tick(T + 30)
    assert status(path)["messages"] == {state: 1}
    api.problem = None
    w.tick(T + 60)
    w.tick(T + 100)
    assert len(api.messages) == int(state == "pending")


def test_mute_cancels_pending_retry(setup):
    api, w, j, path = setup
    w.tick(T)
    api.alerts = [firing()]
    api.problem = "HTTP_429"
    w.tick(T + 30)
    api.problem = None
    api.alerts = [replace(firing(), status="muted")]
    w.tick(T + 60)
    w.tick(T + 120)
    assert not api.messages and status(path)["messages"] == {"superseded": 1}


def test_crash_after_post_does_not_replay_or_mix_with_observe(setup):
    api, w, j, path = setup
    w.tick(T)
    with pytest.raises(ValueError):
        Worker(api, j)
    api.alerts = [firing()]
    w.tick(T + 30)
    with j.db:
        j.db.execute("UPDATE outbox SET state='sending'")
    j.db.close()
    j2 = Journal(path)
    assert status(path)["messages"] == {"unknown": 1}
    Worker(api, j2, live=True).tick(T + 60)
    assert len(api.messages) == 1
    j2.db.close()


def test_storm_preserves_priority_and_rate(setup):
    api, w, j, path = setup
    w.tick(T)
    api.alerts = [firing(str(i)) for i in range(12)] + [replace(firing("p1"), level=1)]
    w.tick(T + 30)
    w.tick(T + 60)
    w.tick(T + 80)
    assert api.messages[0][0].startswith("P1")
    assert len(api.messages) == 6
    assert status(path)["messages"] == {"sent": 6, "pending": 7}


def test_scoped_manifests_and_dry_default():
    cfg = {
        "endpoints": {"alertmanager": "http://am.ops.svc", "metrics": "http://metrics.ops.svc"},
        "keyword": "值班",
        "notify": True,
    }
    args = (cfg, "cloud-alerts:" + "1" * 20, "ops", "group-keys", "local")
    dry = resources(*args)
    assert [i["kind"] for i in dry["items"]] == ["ConfigMap", "Job"]
    assert not json.loads(dry["items"][0]["data"]["config.json"])["notify"]
    assert dry["items"][-1]["spec"]["template"]["spec"]["containers"][0]["args"] == ["check"]
    live = resources(*args, live=True)
    assert [i["kind"] for i in live["items"]] == [
        "ConfigMap",
        "PersistentVolumeClaim",
        "Deployment",
    ]
    pod = live["items"][-1]["spec"]["template"]["spec"]
    assert not pod["automountServiceAccountToken"]
    assert pod["containers"][0]["securityContext"]["readOnlyRootFilesystem"]
    assert {v["key"] for v in pod["volumes"][1]["secret"]["items"]} == {
        "DINGTALK_WEBHOOK_URL",
        "DINGTALK_WEBHOOK_SECRET",
    }
    assert "hostPath" not in str(pod) and "envFrom" not in str(pod)
    with pytest.raises(ValueError):
        resources({**cfg, "secret": "no"}, *args[1:], live=True)
    with pytest.raises(ValueError):
        resources({**cfg, "notify": False}, *args[1:], live=True)


def test_model_list_in_json_string_and_single_name():
    assert has_model('["a","b"]', "a")
    assert has_model(["a", "b"], "b")
    assert has_model("a", "a")
    assert not has_model("ab", "a")


def test_two_reads_of_same_scrape_are_not_proof_of_recovery(setup):
    api, w, _, _ = setup
    w.tick(T)
    api.alerts = [firing()]
    w.tick(T + 30)
    api.alerts = []
    snapshot = api.query
    api.query = lambda service, expr: [{"value": [api.now, T + 55 if "timestamp(" in expr else 1]}]
    w.tick(T + 60)
    w.tick(T + 90)
    w.tick(T + 150)
    assert len(api.messages) == 1
    api.query = snapshot
    w.tick(T + 180)
    assert "已恢复" in api.messages[-1][0]


def test_advisor_refuses_untrusted_model_and_uses_local_guide(setup, monkeypatch):
    from cloudops.alerts.worker import Advisor

    api, w, j, _ = setup
    api.urls = {**api.urls, "holmes": "internal"}
    advisor = w.advisor = Advisor(api, j)

    def bad(*args):
        raise ValueError

    monkeypatch.setattr("cloudops.alerts.worker.consult", bad)
    w.tick(T)
    api.alerts = [firing()]
    w.tick(T + 30)
    assert not api.messages
    advisor.close()
    w.tick(T + 60)
    assert "规则初判" in api.messages[0][1] and j.value("model_failure") == T + 60


def test_existing_pending_approval_is_only_reported_once(setup):
    api, w, j, _ = setup
    api.alerts = []
    w.tick(T)
    api.alerts = [replace(firing(), link="production")]
    w.tick(T + 30)
    api.actions = {"production": (T + 20, T + 40, "pending_approval")}
    w.tick(T + 60)
    w.tick(T + 90)
    assert len(api.messages) == 2 and "待审批" in api.messages[-1][1]
    api.actions = {"production": (T + 20, T + 95, "rejected")}
    w.tick(T + 120)
    assert len(api.messages) == 3 and "被拒绝" in api.messages[-1][1]
    assert j.cases("am")["a"].phase == "open"


def test_upgrade_keeps_pending_messages_baselines_and_counts(tmp_path):
    path = tmp_path / "upgrade.sqlite"
    j = Journal(path)
    j.db.executescript("""ALTER TABLE outbox DROP COLUMN cohort;
        DELETE FROM meta WHERE name='acked_cards';
        INSERT INTO outbox(ref,kind,state,body,heading,created)
        VALUES ('A-1','analysis','sent','body','P2',1),('A-2','analysis','pending','body','P2',2);
        INSERT INTO meta VALUES('am_cutoff',1100);""")
    j.db.close()
    j = Journal(path)
    assert j.value("acked_cards") == 1 and j.value("am_cutoff") == 1100
    assert status(path)["messages"] == {"pending": 1, "sent": 1}
    assert j.dispatch(lambda *_: None, T, {"A"}) == 1
    assert j.value("acked_cards") == 2
    j.db.close()
    path.rename(tmp_path / "closed.sqlite")


def test_probe_burst_keeps_per_pod_status_and_sends_one_card(setup):
    api, w, j, path = setup
    w.tick(T)
    api.alerts = [replace(firing(k), hint="存活探针失败 · HTTP 500") for k in "abcd"]
    w.tick(T + 30)
    assert not api.messages
    w.tick(T + 60)
    assert len(api.messages) == 1 and "同期探针 4 项" in api.messages[0][0]
    assert all(c.ref in api.messages[0][1] for c in j.cases("am").values())
    assert status(path)["messages"] == {"sent": 4} and status(path)["checks"]["acked_cards"] == 1
    api.alerts = api.alerts[:1]
    for n in (90, 120, 150):
        w.tick(T + n)
    assert "同期探针 3 项" in api.messages[-1][0]
    assert j.cases("am")["a"].phase == "open"
    assert all(c.ref in api.messages[-1][1] for c in j.cases("am").values() if c.phase == "closed")


def test_critical_probe_keeps_priority_and_has_no_batch_delay(setup):
    api, w, _, _ = setup
    w.tick(T)
    api.alerts = [replace(firing(k), level=1, hint="存活探针超时") for k in "ab"]
    w.tick(T + 30)
    assert len(api.messages) == 2


def test_probe_silence_before_send_does_not_escape_in_batch(setup):
    api, w, j, _ = setup
    w.tick(T)
    api.alerts = [replace(firing(k), hint="就绪探针失败") for k in "ab"]
    w.tick(T + 30)
    api.alerts[0] = replace(api.alerts[0], status="muted")
    w.tick(T + 60)
    assert len(api.messages) == 1
    assert j.cases("am")["a"].ref not in api.messages[0][1]
