"""Encrypted, named secrets for the standalone worker. No values on the command line."""

import argparse
import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

from cloudops.vault import Vault

FILE = "variables.json"


def validate(data):
    if (
        not isinstance(data, dict)
        or not data
        or not all(
            isinstance(k, str)
            and re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", k)
            and isinstance(v, str)
            and v
            and "\x00" not in v
            for k, v in data.items()
        )
    ):
        raise ValueError


def agent_vault(path):
    return Vault(path, "agent", {FILE: validate})


@lru_cache(maxsize=1)
def _variables(path):
    return agent_vault(path).read(FILE) or {}


def variables():
    path = os.getenv("CLOUDOPS_AGENT_VAULT")
    return _variables(path) if path else {}


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def parse(raw):
    """Support JSON or unambiguous legacy env assignments without executing a shell."""
    if len(raw) > 512 * 1024:
        raise ValueError
    text = raw.decode("utf-8-sig")
    if text.lstrip().startswith("{"):
        data = json.loads(text, object_pairs_hook=_unique)
    else:
        pairs = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name, _, value = line.removeprefix("export ").partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] == "'" and "'" not in value[1:-1]:
                value = value[1:-1]
            elif any(c in value for c in ("$", '"', "'", "\\", " ", "\t")):
                raise ValueError  # Use JSON for expanded or escaped values.
            pairs.append((name.strip(), value))
        data = _unique(pairs)
    validate(data)
    return data


def install(path, raw, replace=False):
    data = parse(raw)
    vault = agent_vault(path)
    if vault.read(FILE) is not None and not replace:
        raise ValueError
    vault.write(FILE, data)
    if vault.read(FILE) != data:
        raise ValueError
    _variables.cache_clear()
    return len(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replace", action="store_true", help="Replace all saved names with the supplied set"
    )
    args = parser.parse_args()
    try:
        path = Path(os.environ["CLOUDOPS_AGENT_VAULT"])
        count = install(path, sys.stdin.buffer.read(512 * 1024 + 1), args.replace)
    except Exception:
        sys.exit("Import refused. Check input, key and data volumes, or an existing configuration.")
    print(f"Encrypted and verified {count} worker variables. Restart the worker to reload.")


if __name__ == "__main__":
    main()
