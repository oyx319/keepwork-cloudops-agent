import json
from datetime import UTC, datetime
from urllib.parse import urlsplit

import pytest

from cloudops.alerts.evidence import Check, Inspector
from cloudops.alerts.report import consult
from cloudops.alerts.signals import digest, project
from cloudops.alerts.transport import Clients, RemoteError, origin

NOW = 1800000000


def iso(t=NOW):
    return datetime.fromtimestamp(t, UTC).isoformat()


def alert(name="ContainerUnhealthy", **labels):
    return dict(
        labels={"alertname": name, **labels},
        status={"state": "active"},
        startsAt=iso(),
        endsAt=iso(NOW + 600),
        annotations={"message": "Liveness probe failed: timeout"},
    )


def keep(**labels):
    return dict(
        labels={"env": "prod", "alertname": "ServerDown", **labels},
        fingerprint="abc",
        lastReceived=iso(),
        status="firing",
    )


@pytest.fixture
def urls():
    return {
        "alertmanager": "http://am.example.svc:9093",
        "metrics": "http://metrics.example.svc:9090",
        "keep": "http://keep.example.svc/v2",
        "holmes": "http://llm.example.svc/api",
        "probes": "http://probe.example.svc",
    }


@pytest.fixture
def config(urls, tmp_path):
    for k in ("HOLMES_API_KEY", "KEEP_API_KEY", "DINGTALK_WEBHOOK_SECRET"):
        (tmp_path / k).write_text("fixture-only")
    (tmp_path / "DINGTALK_WEBHOOK_URL").write_text(
        "https://oapi.dingtalk.com/robot/send?" + "access_" + "token=" + "x" * 32
    )
    return {"endpoints": urls, "keyword": "值班通知", "model": "local"}


@pytest.mark.parametrize(
    "name", ["Watchdog", "InfoInhibitor", "BillingHigh", "欠费提醒", "CreditBalanceAlert"]
)
def test_excluded(name):
    assert project(alert(name), "am", NOW) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"namespace": "dev-pay"},
        {"cluster": "prod", "env": "uat"},
        {"environment": "staging"},
        {"alerttype": "auditing"},
        {"service": "test"},
    ],
)
def test_environment(fields):
    assert project(alert(**fields), "am", NOW) is None


def test_prod_provenance_deduplication_and_silence():
    assert project(keep(prometheus="some-source"), "keep", NOW) is None
    row = keep(env="", account="a", resource_id="r")
    assert project(row, "keep", NOW) is None
    assert project(row, "keep", NOW, [digest("b", "r")]) is None
    assert project(row, "keep", NOW, [digest("a", "r")]).status == "firing"
    row["labels"]["env"] = "dev"
    assert project(row, "keep", NOW, [digest("a", "r")]) is None
    row = alert()
    row["status"]["silencedBy"] = ["id"]
    assert project(row, "am", NOW).status == "muted"
    row["status"] = {"state": "suppressed"}
    assert project(row, "am", NOW).status == "muted"
    assert (
        project(alert(severity="warning"), "am", NOW).key
        == project(alert(severity="critical"), "am", NOW).key
    )


def test_keep_descending_offset(config, tmp_path):
    called = []

    def fetch(url, params, headers):
        assert (
            url.endswith("/alerts/query")
            and params["sort_dir"] == "desc"
            and params["sort_by"] == "lastReceived"
        )
        assert set(headers) == {"X-API-Key"}
        off = params["offset"]
        called.append(off)
        return dict(
            count=101,
            offset=off,
            results=[
                {**keep(), "fingerprint": str(i), "lastReceived": iso(NOW - i)}
                for i in range(off, min(off + 100, 101))
            ],
        )

    assert len(Clients(config, tmp_path, fetch).keep(NOW, NOW - 1000)) == 101
    assert called == [0, 100]
    bad = Clients(config, tmp_path, lambda *args: {"results": [], "offset": 0, "count": 500})
    with pytest.raises(ValueError):
        bad.keep(NOW, NOW - 1)


def test_keep_recognizes_real_start_time():
    row = {**keep(), "firingStartTimeSinceLastResolved": iso(NOW - 400)}
    assert project(row, "keep", NOW).start == NOW - 400


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/a",
        "http://user:pw@metrics.example.svc",
        "http://corp.example.com",
        "http://169.254.169.254",
        "https://example.invalid/?token=bad",
        "http://10.1.1.1",
    ],
)
def test_disallowed_credential_destinations(url):
    with pytest.raises(ValueError):
        origin(url, "keep")


def test_fixed_outbound_and_business_ack(config, tmp_path):
    calls = []

    def fetch(url, body, **kwargs):
        assert (
            urlsplit(url).netloc == "oapi.dingtalk.com" and "&sign=" in url and "timestamp=" in url
        )
        assert "值班通知" in body["markdown"]["title"] and "值班通知" in body["markdown"]["text"]
        assert body["at"] == {"isAtAll": False}
        calls.append(1)
        return {"errcode": 310000, "errmsg": "never forward this"}

    c = Clients(config, tmp_path, fetch)
    with pytest.raises(RemoteError, match="^ding_310000$"):
        c.send("告警", "处理")
    assert len(calls) == 1
    for data in ({}, {"errcode": False}, {"errcode": "0"}):
        c.fetch = lambda *a, d=data, **kw: d
        with pytest.raises(RemoteError):
            c.send("title", "body")
    (tmp_path / "DINGTALK_WEBHOOK_URL").write_text("https://example.invalid/")
    with pytest.raises(ValueError):
        c.send("title", "body")
    assert len(calls) == 1


def test_model_restricted_to_facts_and_ranked_options(config, tmp_path):
    calls = []

    def fetch(url, body, headers, **kwargs):
        assert url.endswith("/api/chat") and set(headers) == {"X-API-Key"}
        calls.append(body)
        return {"analysis": json.dumps({"hypothesis": "probe_timeout"})}

    s = project(
        alert(alerttype="event", container="orders", pod="sensitive-internal-name"), "am", NOW
    )
    c = Clients(config, tmp_path, fetch)
    assert consult(c, s, Check("容器未就绪", False, "not_ready")) == "probe_timeout"
    assert calls[0]["enable_tool_approval"] is True
    assert (
        "orders" not in str(calls)
        and "sensitive" not in str(calls)
        and "Liveness" not in str(calls)
    )
    for result in (
        '{"hypothesis":"unready","command":"change"}',
        '{"hypothesis":"write"}',
        '{"hypothesis":"storage"}',
        "markdown",
    ):
        c.fetch = lambda *a, value=result, **kw: {"analysis": value}
        with pytest.raises(ValueError):
            consult(c, s, Check("ready", True, "ready"))


def test_pod_evidence_requires_fresh_single_series(config, tmp_path):
    s = project(
        alert(alerttype="event", container="svc", namespace="prod", pod="svc-one"), "am", NOW
    )
    c = Clients(config, tmp_path)
    c.query = lambda service, expr: [{"value": [NOW, str(NOW if "timestamp(" in expr else 1)]}]
    assert Inspector(c, NOW).inspect(s, True).healthy is True
    c.query = lambda service, expr: [{"value": [NOW, str(NOW - 360)]}]
    assert Inspector(c, NOW).inspect(s, True).healthy is None
    c.query = lambda service, expr: [{"value": [NOW, str(NOW)]}] * 2
    assert Inspector(c, NOW).inspect(s, True).healthy is None


def test_probe_uses_only_exact_quoted_metric_and_healthy_rule(config, tmp_path):
    c = Clients(config, tmp_path)
    s = project(
        alert("BlackboxProbeFailed", job="blackbox-http", instance="https://internal.invalid"),
        "am",
        NOW,
    )
    check = Inspector(c, NOW)
    rules = [{"name": s.title, "health": "ok", "state": "inactive", "lastEvaluation": iso()}]
    check.rules["probes"] = rules

    def query(service, expr):
        assert service == "probes" and 'instance="https://internal.invalid"' in expr
        return [{"value": [NOW, NOW if "timestamp(" in expr else 1]}]

    c.query = query
    assert check.inspect(s, True).healthy is True
    rules[0]["health"] = "error"
    assert check.inspect(s, True).healthy is None
    bad = project(alert("BlackboxProbeFailed", job="bb", instance='x"} or up{key="v'), "am", NOW)
    assert "instance" not in bad.selector


def test_monitor_drift_never_confirms_recovery(config, tmp_path):
    s = project(alert("PodDown", prometheus="production/metrics"), "am", NOW)
    c = Clients(config, tmp_path)
    client = Inspector(c, NOW)
    client.rules["metrics"] = [
        {"name": "PodDown", "health": "ok", "lastEvaluation": iso(), "state": "inactive"}
    ]
    assert client.rule_health(s) is None
    c.prometheus_names = {"metrics": "production/metrics"}
    assert client.rule_health(s) is True
    client.rules["metrics"][0].update(lastEvaluation=iso(NOW - 1000))
    assert client.rule_health(s) is None


def test_original_executor_correlates_only_matching_resource(config, tmp_path):
    from cloudops.alerts.signals import mirror_link

    (tmp_path / "BRIDGE_TOKEN").write_text("fixture")
    config["endpoints"]["bridge"] = "http://executor.example.svc"
    labels = {
        "env": "pro",
        "cluster": "prod",
        "alertname": "PodDown",
        "namespace": "apps",
        "pod": "api-one",
    }

    def lookup(url, headers):
        assert url.endswith("/v1/tasks") and set(headers) == {"X-Bridge-Token"}
        return {
            "items": [
                {
                    "remediation_status": "rejected",
                    "context_json": json.dumps(
                        {"alerts": [{"fingerprint": "keep-fp", "labels": labels}]}
                    ),
                    "created_at": iso(),
                    "updated_at": iso(NOW + 20),
                }
            ]
        }

    results = Clients(config, tmp_path, lookup).tasks()
    assert results[mirror_link(labels)] == results[digest("keep-fp")] == (NOW, NOW + 20, "rejected")
    for fields in ({"env": "dev"}, {"pod": "api-two"}, {"cluster": "another"}, {"pod": ""}):
        assert mirror_link({**labels, **fields}) not in results


def test_correlate_downstream_5xx_without_exposing_labels(config, tmp_path):
    c = Clients(
        {**config, "mesh_source": "probes", "dependency_aliases": {"telemetry-store": "APM"}},
        tmp_path,
    )
    a = alert(alerttype="event", container="api", namespace="prod", pod="orders-replica-one")
    a["annotations"]["message"] = "Readiness probe failed: HTTP probe failed with statuscode: 500"
    s = project(a, "am", NOW)
    assert "HTTP 500" in s.hint
    destination = "telemetry-store"

    def query(service, expr):
        if service == "probes":
            assert (
                'reporter="source"' in expr and 'kubernetes_pod_name="orders-replica-one"' in expr
            )
            return [
                {
                    "metric": {"destination_service_name": destination, "response_code": "503"},
                    "value": [NOW, "12.75"],
                }
            ]
        return [{"value": [NOW, NOW if "timestamp(" in expr else 1]}]

    c.query = query
    evidence = Inspector(c, NOW).inspect(s, True)
    assert evidence.healthy is True and evidence.code == "downstream"
    assert (
        "APM" in evidence.text
        and "13 次 HTTP 503" in evidence.text
        and "orders-replica-one" not in evidence.text
    )
    destination = "confidential"
    assert "confidential" not in Inspector(c, NOW).inspect(s).text
