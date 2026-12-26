"""Offline prepare, compare/migrate or recover credentials. Outputs counts only."""

import argparse
import sys
from pathlib import Path

from cloudops.vault import MARKER


def run(service, action, base, backup):
    if service == "collector":
        from .accounts import cloud_vault as factory

        root = base / "identities"
    elif service == "console":
        from .external import console_vault as factory

        root = base / "private"
    else:
        raise ValueError
    if action == "check":
        if not (root / MARKER).is_file():
            raise ValueError
        options = {}
    elif action in ("prepare", "compare", "recover"):
        options = {action: backup}
    else:
        raise ValueError
    vault = factory(root, **options)
    if action == "prepare":
        return sum((root / name).exists() for name in vault.validators)
    return sum(vault.read(name) is not None for name in vault.validators)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=("collector", "console"))
    parser.add_argument("action", choices=("prepare", "compare", "recover", "check"))
    parser.add_argument("--snapshot", type=Path)
    args = parser.parse_args()
    backup = args.snapshot or Path("/recovery") / (args.service + ".vault")
    try:
        count = run(args.service, args.action, Path("runtime"), backup)
    except Exception:
        sys.exit("Operation refused. Check original key, data, snapshot and permission settings.")
    print(f"{args.service} {args.action}: {count} credential file(s) verified.")


if __name__ == "__main__":
    main()
