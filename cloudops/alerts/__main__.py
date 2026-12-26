"""Run a single production monitor with a private state directory and no listening socket."""

import argparse
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

from .evidence import Inspector
from .journal import Journal, status
from .report import consult
from .transport import Clients, secret
from .worker import Advisor, Worker


def has_model(value, name):
    """Holmes versions return one name, a list, or a JSON-encoded list."""
    if isinstance(value, str) and value.strip().startswith("["):
        value = json.loads(value)
    return name in value if isinstance(value, list) else name == value


def check(clients, model=False):
    """Read-only source validation. This command has no delivery path."""
    now = int(time.time())
    report = {}
    inspector = Inspector(clients, now)
    reports = clients.am(now)
    report["am_observations"] = len(reports)
    if "keep" in clients.urls:
        kept = clients.keep(now, now - 86400)
        report["keep_observations"] = len(kept)
        reports.extend(kept)
    for service in ("metrics", "probes"):
        if service in clients.urls:
            rows = inspector.rule_set(service)
            report[service + "_rules"] = len(rows)
            report[service + "_healthy"] = sum(x.get("health") == "ok" for x in rows)
            if not rows:
                raise ValueError("empty rules")
    if "bridge" in clients.urls:
        report["bridge_results"] = len(clients.tasks())
    if "holmes" in clients.urls:
        models = clients.fetch(
            clients.urls["holmes"] + "/model",
            headers={"X-API-Key": secret(clients.keys, "HOLMES_API_KEY")},
        )
        report["model_available"] = has_model(models.get("model_name"), clients.model)
        if not report["model_available"]:
            raise ValueError("configured model not present")
    if clients.keyword:
        clients.check_delivery()
        report["validated_locally"] = True
    report["evidence"] = []
    examples = [r for r in reports if r.status == "firing"][:4]
    if model and not examples:
        examples = [r for r in reports if r.status == "resolved"][:1]
    for s in examples:
        evidence = inspector.inspect(s)
        report["evidence"].append(evidence.code)
        if model and "model_observation" not in report:
            report["model_observation"] = consult(clients, s, evidence)
    print(json.dumps(report, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "observe", "check", "status", "ready", "alive"))
    parser.add_argument("--config", type=Path, default=Path("/etc/cloudops/config.json"))
    parser.add_argument("--keys", type=Path, default=Path("/etc/cloudops-keys"))
    parser.add_argument("--state", type=Path, default=Path("/state"))
    parser.add_argument(
        "--consult",
        action="store_true",
        help="Use a redacted live observation for one model check, never send to chat",
    )
    args = parser.parse_args()
    path = args.state / "alerts.sqlite"
    os.umask(0o077)
    if args.command in ("status", "ready", "alive"):
        snapshot = status(path)
        if args.command == "status":
            print(json.dumps(snapshot, ensure_ascii=False))
            return 0
        now = int(time.time())
        marks = snapshot["checks"]
        required = ["heartbeat"]
        if args.command == "ready":
            required += ["am_success"]
            if marks.get("has_keep"):
                required.append("keep_success")
        return 0 if all(-60 <= now - marks.get(key, 0) < 180 for key in required) else 1
    cfg = json.loads(args.config.read_text(encoding="utf8"))
    clients = Clients(cfg, args.keys)
    if args.command == "check":
        check(clients, args.consult)
        return 0
    live = args.command == "run"
    if live and cfg.get("notify") is not True:
        raise ValueError("explicit delivery opt-in required")
    interval = cfg.get("interval", 30)
    timeout = cfg.get("escalate_after", 300)
    if (
        type(interval) is not int
        or not 15 <= interval <= 60
        or type(timeout) is not int
        or not 90 <= timeout <= 3600
    ):
        raise ValueError("invalid timing")
    args.state.mkdir(parents=True, exist_ok=True)
    event = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: event.set())
    signal.signal(signal.SIGINT, lambda *_: event.set())
    import fcntl

    with (args.state / ".alerts.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal = Journal(path)
        with journal.db:
            journal.put("has_keep", int("keep" in clients.urls))
        advisor = Advisor(clients, journal) if live and "holmes" in clients.urls else None
        worker = Worker(clients, journal, live=live, escalate_after=timeout, advisor=advisor)
        try:
            while not event.is_set():
                start = time.monotonic()
                worker.tick()
                counts = status(path)
                print(
                    json.dumps({k: counts[k] for k in ("checks", "cases", "messages", "delivery")}),
                    flush=True,
                )
                if not live:
                    return 0 if counts["checks"].get("am_success") else 1
                event.wait(max(1, interval - (time.monotonic() - start)))
        finally:
            if advisor:
                advisor.close()
            journal.db.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("alert_worker_error", type(exc).__name__, file=sys.stderr)
        sys.exit(2)
