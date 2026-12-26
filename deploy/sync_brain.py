"""Sync the verified public skill catalog to one local, personal wiki.

Run from the host. No directory is mounted into the container. Preview is the
default. Never import rendered incidents or arbitrary server-supplied Markdown.
"""

import argparse
import getpass
import hashlib
import json
import os
import re
import tempfile
import warnings
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

if __package__:
    from .console.catalog import CATALOG, SCHEMA, SOURCE, catalog_version
else:
    from console.catalog import CATALOG, SCHEMA, SOURCE, catalog_version

BASE = "http://127.0.0.1:8080"
PAGE = "_wiki/projects/keepwork-cloudops-agent.md"
INDEX = "_wiki/index.md"
LOG = "_wiki/log.md"
LINK = "[[keepwork-cloudops-agent]]"
ENTRY = "- " + LINK + " — 多云只读巡检、运营复核、技能回放与本机知识交接。"
START = "<!-- cloudops:catalog -->"
END = "<!-- /cloudops:catalog -->"
TITLE = "KeepWork CloudOps 多云运营智能体"


def validate(packet):
    if not isinstance(packet, dict) or set(packet) != {"schema", "revision", "catalog", "checks"}:
        raise ValueError("Unexpected fields")
    checks = packet["checks"]
    if (
        type(packet["schema"]) is not int
        or packet["schema"] != SCHEMA
        or packet["catalog"] != catalog_version()
        or not isinstance(packet["revision"], str)
        or not re.fullmatch("[a-f0-9]{64}", packet["revision"])
        or not isinstance(checks, dict)
        or checks.keys() != CATALOG.keys()
        or not all(type(v) is int and 2 <= v <= 256 for v in checks.values())
    ):
        raise ValueError("Refresh the host catalog and run all controls again")
    return packet


def receipt(packet):
    validate(packet)
    text = json.dumps(packet, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return {"revision": packet["revision"], "receipt": hashlib.sha256(text.encode()).hexdigest()}


def block(packet):
    validate(packet)
    table = "\n".join(
        f"| [{name}]({SOURCE}/tree/main/skills/{k}) | {note} | {packet['checks'][k]} |"
        for k, (name, note) in CATALOG.items()
    )
    return f"""{START}
## 本机验证过的技能目录

规则与文档版本 {packet["revision"][:12]} 已通过 {sum(packet["checks"].values())} 个合成样本。下表列出复核方法，样本通过仅表示预期规则行为符合测试。

| 技能 | 核查方法 | 通过样本 |
| --- | --- | ---: |
{table}

在[本机 RSI 面板](http://127.0.0.1:8080/#rsi)查看版本、回放和草案。规则或文档变更后必须重新回放。模型建议、未审核复盘、资源和账单明细不进入目录。
{END}"""


def project(existing, packet, day):
    body = block(packet)
    if existing is None:
        return f"""---
title: {TITLE}
type: project
tags: [keepwork, cloudops, rsi]
sources: [{SOURCE}, {SOURCE}/blob/main/docs/rsi.md]
updated: {day}
---

# {TITLE}

[项目仓库]({SOURCE})和[本机运营后台](http://127.0.0.1:8080/)用于对照多云采集范围、预算和待复核风险。运维入口见 [[operations-second-brain]]，排查步骤见 [[operations-runbook-catalog]]。

本机采用只读采集和人工复核。账单只作为计费证据。处理续费、变更和资源释放前应由负责人核对授权、预算、备份和回退条件。钉钉联调使用本地模拟身份。

{body}

## Personal comments
"""
    if (
        not existing.startswith("---\ntitle: " + TITLE + "\n")
        or re.search(r"(?mi)^\s*(synced_from|share)\s*:", existing)
        or existing.count(START) != 1
        or existing.count(END) != 1
        or existing.find(END) < existing.find(START)
    ):
        raise ValueError("Refusing to modify an unmanaged or shared page")
    old = existing[existing.index(START) : existing.index(END) + len(END)]
    if old == body:
        return existing
    updated = existing.replace(old, body, 1)
    return re.sub(r"(?m)^updated: \d{4}-\d\d-\d\d$", f"updated: {day}", updated, count=1)


def apply_text(path, existing, packet, day):
    validate(packet)
    if path == PAGE:
        return project(existing, packet, day)
    if not existing:
        raise ValueError("Expected existing wiki metadata")
    if path == INDEX:
        if LINK in existing:
            return existing
        anchor = re.search(r"(?m)^- \[\[operations-runbook-catalog\]\].*$", existing)
        if not anchor:
            raise ValueError("Missing operations catalog")
        return existing[: anchor.end()] + "\n" + ENTRY + existing[anchor.end() :]
    if path != LOG:
        raise ValueError("Unknown destination")
    revision = packet["revision"][:12]
    marker = f"CloudOps 技能目录 {revision}"
    if marker in existing:
        return existing
    return (
        existing
        + ("" if existing.endswith("\n") else "\n")
        + f"""
## [{day}] ingest | {marker} (Oyx)

更新 {LINK} 的核查方法与合成回放结果。仅保留本机个人知识，不包含运营数据。
"""
    )


def safe_path(root, rel):
    path = root / rel
    if (
        path.resolve() != path
        or not path.parent.is_dir()
        or any(
            x.is_symlink() or x.is_junction()
            for x in (path, *path.parents)
            if x != root and root in x.parents
        )
    ):
        raise ValueError("Unexpected wiki link or location")
    return path


def update(root, packet, apply=False, day=None):
    validate(packet)
    root = root.resolve(strict=True)
    day = day or str(datetime.now(timezone(timedelta(hours=8))).date())
    changes = []
    for name in (PAGE, INDEX, LOG):
        path = safe_path(root, name)
        original = path.read_bytes() if path.is_file() else None
        src = original.decode("utf8").replace("\r\n", "\n") if original is not None else None
        updated = apply_text(name, src, packet, day)
        if updated == src:
            continue
        if original and b"\r\n" in original:
            # Preserve even mixed line endings in the append-only log and the wiki index.
            if name == LOG:
                content = original + updated[len(src) :].replace("\n", "\r\n").encode()
            elif name == INDEX:
                anchor = re.search(rb"(?m)^- \[\[operations-runbook-catalog\]\][^\n]*", original)
                pos = anchor.end()
                content = (
                    original[:pos]
                    + b"\n"
                    + ENTRY.encode()
                    + (b"\r" if original[pos - 1 : pos] == b"\r" else b"")
                    + original[pos:]
                )
            else:
                content = updated.replace("\n", "\r\n").encode()
        else:
            content = updated.encode()
        changes.append((name, path, original, content))
    if apply:
        for name, path, before, material in changes:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                f.write(material)
                temp = Path(f.name)
            try:
                if (
                    safe_path(root, name) != path
                    or (path.read_bytes() if path.exists() else None) != before
                ):
                    raise ValueError("Wiki changed during sync. Review before retrying.")
                os.replace(temp, path)
                if path.read_bytes() != material:
                    raise ValueError("Verification failed")
            finally:
                temp.unlink(missing_ok=True)
    return [c[0] for c in changes]


@contextmanager
def console_session(client, name):
    """Use a temporary console session. Do not accept passwords on the command line."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            secret = getpass.getpass("CloudOps password: ")
        except (getpass.GetPassWarning, EOFError):
            raise SystemExit(
                "An interactive terminal with hidden password input is required."
            ) from None
    response = client.post("/auth/login", json={"name": name, "password": secret})
    del secret
    if response.status_code != 200:
        raise SystemExit("Console sign-in failed. Check the local account and try again later.")
    user = client.get("/auth/session").raise_for_status().json()["user"]
    if not user:
        raise SystemExit("No active console session.")
    client.headers["X-CloudOps-Session"] = user["tag"]
    try:
        if "rsi" not in user["permissions"]:
            raise SystemExit("Use an administrator or operations account for RSI sync.")
        yield
    finally:
        client.post("/auth/logout").raise_for_status()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--user", help="CloudOps administrator or operations username")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with (
        httpx.Client(
            base_url=BASE,
            timeout=12,
            trust_env=False,
            follow_redirects=False,
            headers={"X-CloudOps": "local", "Origin": BASE},
        ) as client,
        console_session(client, args.user or input("CloudOps username: ").strip()),
    ):
        data = client.get("/console/learning/packet")
        if data.status_code != 200:
            raise SystemExit("Run all RSI tests in the local console first")
        packet = validate(data.json())
        changes = update(args.root, packet, args.apply)
        print(
            "applied" if args.apply else "preview",
            packet["revision"][:12],
            sum(packet["checks"].values()),
            changes,
        )
        if args.apply:
            if update(args.root, packet):
                raise SystemExit("Verification mismatch; no receipt")
            client.post("/console/learning/receipt", json=receipt(packet)).raise_for_status()
            print("Verified local wiki, receipt recorded. No push.")


if __name__ == "__main__":
    main()
