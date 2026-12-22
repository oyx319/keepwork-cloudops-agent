"""Collector-only credential import via stdin. Never echo input or validation errors."""

import json
import os
import sys
from pathlib import Path

from .accounts import READERS, validate


def ingest():
    os.umask(0o077)
    root = Path("runtime/identities")
    root.mkdir(exist_ok=True, mode=0o700)
    data = json.loads(sys.stdin.buffer.read(16384))
    if set(data) != set(READERS):
        raise ValueError
    for name, item in data.items():
        validate(name, item, False)
    if data["xiong1"]["ak"] == data["xiong2"]["ak"]:
        raise ValueError
    for name, item in data.items():
        path = root / (name + ".tmp")
        path.write_text(json.dumps(item), encoding="utf8")
        os.chmod(path, 0o600)
        os.replace(path, root / (name + ".json"))
    print("Imported four account profiles.")


if __name__ == "__main__":
    try:
        ingest()
    except Exception:
        sys.exit("Profile import failed. Check input or volume permissions.")
