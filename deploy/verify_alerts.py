"""Run inside the network-disabled alert image. No external service or real secret."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cloudops.alerts.journal import Journal, status
from cloudops.alerts.transport import Clients
from cloudops.alerts.worker import Worker

state = Path("/state")
start = 1800000000
sent = []
now = start


def iso(stamp):
    return datetime.fromtimestamp(stamp, UTC).isoformat()


def replay(url, body=None, headers=None, **options):
    parsed = urlsplit(url)
    if parsed.path == "/api/v2/alerts":
        if now != start + 30:
            return []
        return [
            {
                "labels": {
                    "namespace": "prod",
                    "pod": "demoapi-one",
                    "container": "orders",
                    "alerttype": "event",
                    "alertname": "ContainerUnhealthy",
                    "severity": "warning",
                },
                "startsAt": iso(start + 15),
                "endsAt": iso(start + 90),
                "status": {"state": "active"},
                "annotations": {"message": "Liveness probe failed: timeout"},
            }
        ]
    if parsed.path == "/api/v1/query":
        q = parse_qs(parsed.query)["query"][0]
        value = now if "timestamp" in q else int("ready" in q)
        return {
            "status": "success",
            "data": {"resultType": "vector", "result": [{"value": [now, str(value)]}]},
        }
    if parsed.path == "/robot/send":
        sent.append(body["markdown"])
        return {"errcode": 0}
    raise AssertionError("unexpected destination")


if __name__ == "__main__":
    assert os.getuid() == 10001
    assert not os.access("/app", os.W_OK)
    (state / "DINGTALK_WEBHOOK_URL").write_text(
        "https://oapi.dingtalk.com/robot/send?" + "access_" + "token=" + "x" * 32
    )
    api = Clients(
        {
            "endpoints": {
                "alertmanager": "http://am.example.svc",
                "metrics": "http://prom.example.svc",
            },
            "signed": False,
            "keyword": "通知",
        },
        state,
        replay,
    )
    db = state / "alerts.sqlite"
    for i in (0, 30, 60, 90, 120):
        now = start + i
        journal = Journal(db)
        worker = Worker(api, journal, live=True)
        assert worker.tick(now) == {"A"}
        journal.db.close()
    info = status(db)
    assert info["messages"] == {"sent": 2} and info["cases"] == {"closed": 1}
    assert len(sent) == 2 and "分析报告" in sent[0]["title"] and "已恢复" in sent[1]["title"]
    assert all("通知" in item["text"] and info["recent"][0]["ref"] in item["text"] for item in sent)
    print(json.dumps({"offline": "ok", "events": info["cases"], "test_cards": len(sent)}))
