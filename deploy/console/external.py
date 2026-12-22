"""External inference for the loopback-only console. No implicit provider or fallback."""

import asyncio
import ipaddress
import json
import os
import re
import socket
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from cloudops.store import encode

SUFFIXES = {"responses": "/responses", "chat": "/chat/completions", "messages": "/messages"}
FIELDS = {"id", "label", "base", "protocol", "model", "timeout", "tokens", "key"}
TEST_INPUT = "Reply with just the two letters OK."
KNOWN_ERRORS = {
    400: "请求参数不兼容，请检查接口格式、模型及输出上限",
    401: "身份验证失败，请更换 API Key",
    402: "模型账户额度不足",
    403: "模型访问被拒绝，请检查地域和授权范围",
    404: "未找到接口或模型，请检查基础地址和模型名",
    408: "模型请求超时",
    422: "模型不支持当前参数，请核对接口格式",
    429: "模型额度或频率受限，请稍后再试",
    503: "模型服务暂时不可用",
}


class EndpointError(ValueError):
    pass


def normalize(raw, protocol):
    if not isinstance(protocol, str) or protocol not in SUFFIXES:
        raise HTTPException(400, "选择支持的模型协议")
    error = HTTPException(400, "请填写外部 HTTPS 基础地址，不能含密钥、查询参数、IP 或内网地址")
    if (
        not isinstance(raw, str)
        or len(raw) > 320
        or not re.fullmatch(
            r"https://[a-zA-Z0-9.-]+(:\d{1,5})?(?:/[\w.-]+)*/?", raw, flags=re.ASCII
        )
    ):
        raise error
    try:
        url = urlsplit(raw)
        host = url.hostname
        port = url.port
    except ValueError:
        raise error from None
    if (
        not host
        or port == 0
        or len(host) > 253
        or "." not in host
        or host.endswith(
            (
                ".localhost",
                ".internal",
                ".local",
                ".localdomain",
                ".home.arpa",
                ".arpa",
                ".lan",
                ".onion",
            )
        )
    ):
        raise error
    if not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")
    ):
        raise error
    if not re.fullmatch("[a-z]{2,63}", host.rsplit(".", 1)[-1]) or any(
        p in (".", "..") for p in url.path.split("/")
    ):
        raise error
    path = url.path.rstrip("/")
    for kind, suffix in SUFFIXES.items():
        if path.endswith(suffix):
            if kind != protocol:
                raise HTTPException(400, "地址后缀与接口格式不一致")
            path = path[: -len(suffix)]
            break
    return "https://" + host + (f":{port}" if port and port != 443 else "") + path


def form(payload, previous=None):
    if (
        not isinstance(payload, dict)
        or set(payload) != FIELDS
        or not all(isinstance(payload[k], str) for k in FIELDS - {"timeout", "tokens"})
    ):
        raise HTTPException(400, "模型配置字段不完整")
    cfg = {k: (v.strip() if isinstance(v, str) else v) for k, v in payload.items()}
    if not re.fullmatch(r"[\w .+()/·-]{1,40}", cfg["label"]):
        raise HTTPException(400, "配置名称需为 1 至 40 个常用字符")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_:./@+-]{0,159}", cfg["model"]):
        raise HTTPException(400, "请输入可用的模型名或推理接入点 ID")
    if (
        type(cfg["tokens"]) is not int
        or not 128 <= cfg["tokens"] <= 4096
        or type(cfg["timeout"]) is not int
        or not 5 <= cfg["timeout"] <= 90
    ):
        raise HTTPException(400, "超时应为 5 至 90 秒，输出上限应为 128 至 4096")
    cfg["base"] = normalize(cfg["base"], cfg["protocol"])
    if not cfg["key"] and previous and previous.get("key"):
        if (previous["base"], previous["protocol"]) != (cfg["base"], cfg["protocol"]):
            raise HTTPException(400, "修改地址或协议后须重新输入对应的 API Key")
        cfg["key"] = previous["key"]
    if cfg["key"] and not re.fullmatch(r"[\x21-\x7e]{6,2048}", cfg["key"]):
        raise HTTPException(400, "请检查 API Key 的长度和空格")
    public = encode([cfg[k] for k in ("model", "label", "base")])
    if (cfg["key"] and cfg["key"] in public) or re.search(
        r"\b(?:sk-|ghp_|AKID)[A-Za-z0-9_-]{12,}", public
    ):
        raise HTTPException(400, "密钥只能放入 API Key 字段")
    return cfg


class Profiles:
    def __init__(self, root=Path("runtime/private")):
        self.root = Path(root)
        self.path = self.root / "models.json"
        self.value = {"version": 0, "active": "", "profiles": {}}
        self.error = False
        try:
            if self.path.is_file():
                data = json.loads(self.path.read_text(encoding="utf8"))
                if (
                    set(data) != {"version", "active", "profiles"}
                    or type(data["version"]) is not int
                ):
                    raise ValueError
                if data["active"] and data["active"] not in data["profiles"]:
                    raise ValueError
                for identity, record in data["profiles"].items():
                    if not re.fullmatch("[0-9a-f]{16}", identity) or record["id"] != identity:
                        raise ValueError
                    parsed = form({k: record[k] for k in FIELDS})
                    if any(record[k] != v for k, v in parsed.items()):
                        raise ValueError
                    if type(record["verified"]) is not int or (
                        data["active"] == identity and (not record["verified"] or not record["key"])
                    ):
                        raise ValueError
                self.value = data
        except (HTTPException, TypeError, AttributeError, ValueError, OSError, KeyError):
            self.error = True

    def current(self):
        return self.value["profiles"].get(self.value["active"])

    def public(self):
        return {
            "version": self.value["version"],
            "active": self.value["active"],
            "storage_error": self.error,
            "profiles": [
                {
                    **{k: item[k] for k in (FIELDS | {"verified"}) - {"key"}},
                    "has_key": bool(item["key"]),
                }
                for item in self.value["profiles"].values()
            ],
        }

    def check(self, version):
        if self.error:
            raise HTTPException(503, "配置文件不可用，已暂停外部调用")
        if type(version) is not int or version != self.value["version"]:
            raise HTTPException(409, "配置已变更，请关闭面板后刷新重试")

    def commit(self, profiles, active):
        next_value = {"version": self.value["version"] + 1, "active": active, "profiles": profiles}
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(
                dir=self.root, mode="w", encoding="utf8", delete=False
            ) as temp:
                path = Path(temp.name)
                try:
                    os.chmod(path, 0o600)
                    temp.write(encode(next_value))
                    temp.flush()
                    os.fsync(temp.fileno())
                finally:
                    temp.close()
            os.replace(path, self.path)
        except OSError:
            if "path" in locals():
                path.unlink(missing_ok=True)
            raise HTTPException(503, "无法写入本机模型配置") from None
        self.value = next_value

    def change(self, op, payload):
        self.check(payload.get("version"))
        profiles = dict(self.value["profiles"])
        active = self.value["active"]
        if op == "save" and set(payload) == {"profile", "version"}:
            data = payload["profile"]
            if not isinstance(data, dict) or not isinstance(data.get("id"), str):
                raise HTTPException(400, "请检查配置编号")
            identity = data["id"]
            if identity and identity not in profiles:
                raise HTTPException(404, "配置已移除")
            if not identity and len(profiles) >= 12:
                raise HTTPException(400, "最多可保存 12 个模型配置")
            old = profiles.get(identity)
            item = form(data, old)
            if any(
                k != identity and p["label"].casefold() == item["label"].casefold()
                for k, p in profiles.items()
            ):
                raise HTTPException(400, "配置名称已存在")
            identity = identity or os.urandom(8).hex()
            item["id"] = identity
            unchanged = old and all(item[k] == old[k] for k in FIELDS - {"label"})
            item["verified"] = old["verified"] if unchanged else 0
            profiles[identity] = item
            if identity == active and not unchanged:
                active = ""
        elif (
            set(payload) == {"id", "version"}
            and isinstance(payload["id"], str)
            and payload["id"] in profiles
        ):
            identity = payload["id"]
            if op == "delete":
                del profiles[identity]
                if active == identity:
                    active = ""
            elif op == "disable" and active == identity:
                active = ""
            elif op == "activate":
                if not profiles[identity]["verified"] or not profiles[identity]["key"]:
                    raise HTTPException(409, "请先通过连接测试")
                active = identity
            else:
                raise HTTPException(400, "无效的配置操作")
        else:
            raise HTTPException(400, "配置内容错误")
        self.commit(profiles, active)
        return identity

    def tested(self, item, ok):
        profiles = dict(self.value["profiles"])
        profiles[item["id"]] = {**item, "verified": int(time.time()) if ok else 0}
        active = self.value["active"]
        self.commit(profiles, "" if not ok and active == item["id"] else active)


async def resolve_public(host, port):
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    candidates = []
    for entry in infos:
        ip = ipaddress.ip_address(entry[4][0])
        # Some desktop DNS proxies assign synthetic addresses only in this range.
        # Keep the TLS hostname, no redirects, and the other address checks intact.
        proxy_alias = os.getenv("CLOUDOPS_MODEL_DNS") == "fake-ip" and ip in ipaddress.ip_network(
            "198.18.0.0/15"
        )
        if (
            (not ip.is_global and not proxy_alias)
            or ip.is_multicast
            or ip.is_reserved
            or ip.version == 6
            and (
                ip.ipv4_mapped
                or ip.sixtofour
                or ip.teredo
                or ip in ipaddress.ip_network("64:ff9b::/96")
            )
        ):
            raise EndpointError
        candidates.append(ip)
    if not candidates:
        raise EndpointError
    return str(min(candidates, key=lambda ip: ip.version))


class ExternalTransport(httpx.AsyncHTTPTransport):
    """Connect to the verified public address, preserving the original Host and TLS SNI."""

    async def handle_async_request(self, request):
        url = request.url
        if url.scheme != "https":
            raise EndpointError
        ip = await resolve_public(url.host, url.port or 443)
        request.extensions["sni_hostname"] = url.host
        request.url = url.copy_with(host=ip)
        return await super().handle_async_request(request)


def request_spec(item, instructions, text, probe):
    kind = item["protocol"]
    endpoint = normalize(item["base"], kind) + SUFFIXES[kind]
    key = item["key"]
    if not key:
        raise ValueError
    limit = min(item["tokens"], 128) if probe else item["tokens"]
    headers = {"Authorization": "Bearer " + key, "Accept-Encoding": "identity"}
    payload = {"model": item["model"]}
    if kind == "responses":
        payload.update(store=False, max_output_tokens=limit, instructions=instructions, input=text)
    elif kind == "messages":
        headers = {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "Accept-Encoding": "identity",
        }
        payload.update(
            system=instructions, max_tokens=limit, messages=[{"role": "user", "content": text}]
        )
    else:
        payload.update(
            messages=[
                {"role": "system", "content": instructions},
                {"role": "user", "content": text},
            ],
            stream=False,
        )
        if urlsplit(item["base"]).hostname == "api.openai.com":
            payload.update(max_completion_tokens=limit, store=False)
        else:
            payload.update(max_tokens=limit)
    return endpoint, headers, payload


def parse(kind, data):
    if kind == "responses":
        if data.get("status") != "completed":
            raise ValueError
        raw = "".join(
            b["text"]
            for m in data["output"]
            for b in m.get("content", [])
            if b.get("type") == "output_text"
        )
    elif kind == "messages":
        if data["stop_reason"] not in ("end_turn", "stop_sequence"):
            raise ValueError
        raw = "".join(b["text"] for b in data["content"] if b.get("type") == "text")
    else:
        choice = data["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError
        raw = choice["message"]["content"]
    if not isinstance(raw, str):
        raise ValueError
    return re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()


async def invoke(item, instructions, text, transport=None, probe=False):
    try:
        url, headers, body = request_spec(item, instructions, text, probe)
        timeout = item["timeout"]
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(
                transport=transport or ExternalTransport(trust_env=False),
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(timeout, connect=min(10, timeout)),
            ) as client,
            client.stream("POST", url, headers=headers, json=body) as response,
        ):
            if 300 <= response.status_code < 400:
                return "", "禁止跟随重定向，请核对最终地址"
            if response.status_code != 200:
                return "", KNOWN_ERRORS.get(response.status_code, "模型接口响应异常")
            if response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError
            chunks = bytearray()
            async for chunk in response.aiter_bytes():
                if len(chunks) + len(chunk) > 262144:
                    raise ValueError
                chunks.extend(chunk)
            output = parse(item["protocol"], json.loads(chunks))
        if not output or item["key"] in output:
            raise ValueError
        if probe:
            if not re.fullmatch(r"(?i)OK[.。!！]?", output):
                return "", "接口返回格式有效，但未按约定返回 OK。请核对模型和模板"
            return "OK", ""
        if not 12 <= len(output) <= 650 or re.search(
            r"(?i)https?:|已完成(续费|修复)|已执行|<think|</think>|curl |kubectl |sudo |rm -|Bearer |sk-[a-z0-9]|\x00",
            output,
        ):
            raise ValueError
        return output, ""
    except EndpointError:
        return "", "目标地址未通过公网校验，请使用外部 HTTPS 服务"
    except (httpx.TimeoutException, TimeoutError):
        return "", "模型连接或响应超时"
    except (httpx.HTTPError, OSError):
        return "", "无法连接模型服务，请检查地址、网络和证书"
    except (
        TypeError,
        ValueError,
        AttributeError,
        KeyError,
        IndexError,
        RecursionError,
        OverflowError,
    ):
        return "", "模型输出未通过校验，请检查协议或输出上限"
