"""Small, bounded client for pinned origins. No redirects, proxy discovery or raw errors."""

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from .signals import digest, epoch, mirror_link, project

MAX_BYTES = 4 * 1024 * 1024
KEYWORD = re.compile(r"[\u4e00-\u9fffA-Za-z0-9 _.,，。·!！【】\[\]\-]{1,40}")
SERVICES = {"alertmanager", "metrics", "probes", "keep", "holmes", "bridge"}
EXECUTIONS = {
    "success": "既有执行器回报成功，仍以监控复测为准",
    "failed": "既有执行器回报失败，请人工接手",
    "approval_pending": "既有预案待审批，尚未执行",
    "pending_approval": "既有预案待审批，尚未执行",
    "approval_rejected": "既有处置申请已被拒绝",
    "rejected": "既有处置申请已被拒绝",
    "approval_expired": "既有处置审批已过期",
    "skipped": "既有执行器跳过处置，未执行变更",
    "error": "既有执行器异常，需要人工核查",
}


class RemoteError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def request(url, body=None, headers=None, timeout=6, limit=MAX_BYTES):
    parts = urlsplit(url)
    conn = (http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection)(
        parts.hostname, parts.port, timeout=timeout
    )
    try:
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        data = (
            None if body is None else json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        )
        conn.request(
            "GET" if data is None else "POST",
            path,
            data,
            {"Content-Type": "application/json", **(headers or {})},
        )
        r = conn.getresponse()
        if r.status != 200:
            raise RemoteError("HTTP_" + str(r.status))
        raw = r.read(limit + 1)
        if len(raw) > limit:
            raise RemoteError("oversize")
        return json.loads(raw)
    except (http.client.HTTPException, OSError, ValueError):
        raise RemoteError("transport") from None
    finally:
        conn.close()


def origin(value, service):
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if (
        not host
        or parsed.scheme not in ("http", "https")
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or re.search(r"[\s\\]", value)
    ):
        raise ValueError("invalid service origin")
    if parsed.scheme == "http":
        cluster = host.endswith((".svc", ".svc.cluster.local"))
        if not cluster:
            if service in ("keep", "holmes", "bridge"):
                raise ValueError("API credentials require cluster DNS or TLS")
            ip = ipaddress.ip_address(host)
            if (
                not ip.is_private
                or ip.is_link_local
                or ip.is_unspecified
                or ip.is_loopback
                or ip.is_multicast
                or ip.is_reserved
            ):
                raise ValueError("private monitoring endpoint required")
    return value.rstrip("/")


def secret(directory, key):
    # Read on use to pick up rotation in a projected Secret volume.
    value = (Path(directory) / key).read_text(encoding="utf-8").strip()
    if not value or len(value) > 4096 or re.search(r"[\r\n\x00]", value):
        raise ValueError("missing secret")
    return value


def webhook(directory, signed, now_ms):
    url = secret(directory, "DINGTALK_WEBHOOK_URL")
    parts = urlsplit(url)
    params = parse_qs(parts.query, strict_parsing=True)
    if (
        parts.scheme != "https"
        or parts.netloc != "oapi.dingtalk.com"
        or parts.path != "/robot/send"
        or parts.fragment
        or set(params) != {"access_token"}
        or len(params["access_token"]) != 1
        or not re.fullmatch(r"[a-zA-Z0-9_-]{16,256}", params["access_token"][0])
    ):
        raise ValueError("invalid group webhook")
    if signed:
        key = secret(directory, "DINGTALK_WEBHOOK_SECRET")
        sig = hmac.new(key.encode(), f"{now_ms}\n{key}".encode(), hashlib.sha256).digest()
        url += "&" + urlencode({"timestamp": now_ms, "sign": base64.b64encode(sig).decode()})
    return url


class Clients:
    def __init__(self, config, keys, fetch=request):
        self.urls = {
            name: origin(value, name)
            for name, value in config["endpoints"].items()
            if name in SERVICES
        }
        if not self.urls.keys() >= {"alertmanager", "metrics"}:
            raise ValueError("source endpoints missing")
        self.approved = set(config.get("production_resources", []))
        self.prometheus_names = config.get("prometheus_names", {})
        self.mesh = config.get("mesh_source")
        self.aliases = config.get("dependency_aliases", {})
        if self.mesh and (self.mesh not in ("probes", "metrics") or self.mesh not in self.urls):
            raise ValueError("invalid service mesh source")
        if (
            not isinstance(self.aliases, dict)
            or len(self.aliases) > 100
            or any(
                not re.fullmatch(r"[a-z0-9-]{1,63}", key)
                or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9 -]{1,32}", alias)
                for key, alias in self.aliases.items()
            )
        ):
            raise ValueError("invalid service aliases")
        self.model = config.get("model", "")
        self.keyword = config.get("keyword", "").strip()
        self.keys = keys
        self.signed = config.get("signed", True)
        self.fetch = fetch
        if (
            type(self.signed) is not bool
            or "holmes" in self.urls
            and not re.fullmatch(r"[a-zA-Z0-9._/-]{1,120}", self.model)
        ):
            raise ValueError("invalid config")

    def check_delivery(self):
        if not KEYWORD.fullmatch(self.keyword):
            raise ValueError("group keyword required")
        webhook(self.keys, self.signed, int(time.time() * 1000))

    def send(self, title, text):
        self.check_delivery()
        msg = {
            "msgtype": "markdown",
            "markdown": {
                "title": self.keyword + " · " + title,
                "text": "### " + self.keyword + " · " + title + "\n\n" + text,
            },
            "at": {"isAtAll": False},
        }
        if len(json.dumps(msg, ensure_ascii=False).encode()) > 6000:
            raise ValueError("oversized card")
        body = self.fetch(
            webhook(self.keys, self.signed, int(time.time() * 1000)), msg, timeout=8, limit=16384
        )
        code = body.get("errcode") if isinstance(body, dict) else None
        if type(code) is not int or code != 0:
            raise RemoteError(
                "ding_" + (str(code) if type(code) is int and abs(code) < 1000000000 else "invalid")
            )

    def am(self, now):
        items = self.fetch(
            self.urls["alertmanager"]
            + "/api/v2/alerts?active=true&silenced=true&inhibited=true&unprocessed=true"
        )
        if not isinstance(items, list):
            raise ValueError("invalid alertmanager snapshot")
        return [s for item in items if (s := project(item, "am", now))]

    def keep(self, now, since):
        # Keep's plain /alerts endpoint is not ordered by lastReceived.
        headers = {"X-API-Key": secret(self.keys, "KEEP_API_KEY")}
        found = {}
        page = 100
        previous = None
        for offset in range(0, 5000, page):
            obj = self.fetch(
                self.urls["keep"] + "/alerts/query",
                {"sort_by": "lastReceived", "sort_dir": "desc", "limit": page, "offset": offset},
                headers,
            )
            items = obj["results"]
            if (
                not isinstance(items, list)
                or obj["offset"] != offset
                or len(items) > page
                or type(obj["count"]) is not int
            ):
                raise ValueError("invalid Keep page")
            oldest = now + 120
            for raw in items:
                stamp = epoch(raw["lastReceived"])
                if stamp > oldest:
                    raise ValueError("unsorted Keep page")
                oldest = stamp
                if s := project(raw, "keep", now, self.approved):
                    if s.key not in found or found[s.key].seen < s.seen:
                        found[s.key] = s
            if offset + len(items) >= obj["count"] or oldest < since:
                return list(found.values())
            if len(items) != page or items == previous:
                break
            previous = items
        raise ValueError("incomplete Keep window")

    def tasks(self):
        obj = self.fetch(
            self.urls["bridge"] + "/v1/tasks",
            headers={"X-Bridge-Token": secret(self.keys, "BRIDGE_TOKEN")},
        )
        results = {}
        for row in obj["items"]:
            status = row.get("remediation_status")
            if status not in EXECUTIONS or not row.get("context_json"):
                continue
            try:
                for a in json.loads(row["context_json"])["alerts"]:
                    keys = [mirror_link(a.get("labels"))]
                    if a.get("fingerprint"):
                        keys.append(digest(a["fingerprint"]))
                    record = (epoch(row["created_at"]), epoch(row["updated_at"]), status)
                    for key in keys:
                        if key and (key not in results or results[key][:2] < record[:2]):
                            results[key] = record
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        return results

    def query(self, service, expr):
        resp = self.fetch(
            self.urls[service] + "/api/v1/query?" + urlencode({"query": expr, "timeout": "4s"}),
            timeout=5,
            limit=256 * 1024,
        )
        if (
            resp.get("status") != "success"
            or resp.get("warnings")
            or resp["data"]["resultType"] != "vector"
        ):
            raise RemoteError("invalid_metric")
        return resp["data"]["result"]
