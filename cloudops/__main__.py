import argparse
import json
import tempfile
from pathlib import Path

from cloudops.agents.engine import ingest
from cloudops.app import settings
from cloudops.integrations.ding import command
from cloudops.rsi.knowledge import GitHub, improve
from cloudops.store import Store
from cloudops.workflows.approval import Approvals


def demo():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = json.loads(Path("config.example.json").read_text(encoding="utf8"))
        cfg["runtime"] = tmp
        store = Store(Path(tmp) / "demo.db")

        def sample(size):
            return ingest(
                store,
                cfg,
                "qiniu",
                "script",
                {"checks": [{"resource": "app.js", "status": 200, "bytes": size}]},
            )

        ref = sample(0)[0]
        sample(0)
        print(command(store, cfg, "example-ops", "事件"))
        flow = Approvals(store, cfg)
        aid = flow.propose("example-ops", ref)
        print("审批", flow.decide("example-ops", aid, True))
        print("模拟执行", flow.dispatch(aid, lambda *_: "offline-fixture"))
        sample(500)
        print("恢复复测", flow.reconcile("example-ops", aid, True, "offline-check"))
        improve(store, cfg)
        print("RSI", command(store, cfg, "example-admin", "改进"))
        print(
            "草案文件", [p.name for p in Path(tmp).rglob("*") if p.is_file() and p.suffix != ".db"]
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("demo", "serve", "export"))
    parser.add_argument("--pr", type=int)
    args = parser.parse_args()
    if args.command == "demo":
        demo()
    elif args.command == "serve":
        import uvicorn

        uvicorn.run("cloudops.app:app", host="0.0.0.0", port=8080, workers=1)
    else:
        cfg = settings()
        print(GitHub().export(args.pr, cfg["reviewers"], cfg["sync_outbox"]))


if __name__ == "__main__":
    main()
