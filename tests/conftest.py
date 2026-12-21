import json
from pathlib import Path

import pytest

from cloudops.agents.engine import ingest
from cloudops.store import Store


@pytest.fixture
def cfg(tmp_path):
    cfg = json.loads(Path("config.example.json").read_text())
    cfg["runtime"] = str(tmp_path)
    return cfg


@pytest.fixture
def db(tmp_path):
    return Store(tmp_path / "test.db")


@pytest.fixture
def sample(db, cfg):
    def post(size=0, name="app.js", acct="qiniu"):
        return ingest(
            db, cfg, acct, "script", {"checks": [{"resource": name, "bytes": size, "status": 200}]}
        )

    return post
