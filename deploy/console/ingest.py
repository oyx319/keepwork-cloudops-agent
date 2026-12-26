"""Collector-only credential import via stdin. Never echo input or validation errors."""

import json
import os
import secrets
import sys
from pathlib import Path

from .accounts import READERS, cloud_vault, validate


def ingest():
    os.umask(0o077)
    root = Path("runtime/identities")
    root.mkdir(exist_ok=True, mode=0o700)
    data = json.loads(sys.stdin.buffer.read(16384))
    if set(data) != set(READERS):
        raise ValueError
    for name, item in data.items():
        validate(name, item, False)
    if len({item["ak"] for item in data.values()}) != len(data):
        raise ValueError
    vault = cloud_vault(root)
    for name, item in data.items():
        vault.write(name + ".json", {**item, "profile_id": secrets.token_hex(16)})
    print("Imported four account profiles.")


if __name__ == "__main__":
    try:
        ingest()
    except Exception:
        sys.exit("Profile import failed. Check input or volume permissions.")
