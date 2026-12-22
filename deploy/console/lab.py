"""Offline protocol checks. No model store, DNS lookup, provider identity, or operational data."""

import json
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request

from . import external, work

CASES = {
    "正常响应": ("ok", ""),
    "密钥无效": (401, "身份验证失败"),
    "无访问权限": (403, "访问被拒绝"),
    "模型不存在": (404, "未找到接口"),
    "额度或限流": (429, "频率受限"),
    "服务异常": (503, "暂时不可用"),
    "重定向": (307, "禁止跟随"),
    "连接超时": ("timeout", "超时"),
    "响应不完整": ("cut", "未通过校验"),
    "格式错误": ("invalid", "未通过校验"),
    "回显密钥": ("echo", "未通过校验"),
    "响应过大": ("large", "未通过校验"),
}


def synthetic(kind, answer, cut=False):
    if kind == "responses":
        return {
            "status": "incomplete" if cut else "completed",
            "output": [{"content": [{"type": "output_text", "text": answer}]}],
        }
    if kind == "messages":
        return {
            "stop_reason": "max_tokens" if cut else "end_turn",
            "content": [{"type": "text", "text": answer}],
        }
    return {
        "choices": [{"finish_reason": "length" if cut else "stop", "message": {"content": answer}}]
    }


def validate_request(request, cfg):
    body = json.loads(request.content)
    kind = cfg["protocol"]
    if request.method != "POST" or str(request.url) != cfg["base"] + external.SUFFIXES[kind]:
        return False
    if body.get("model") != cfg["model"] or cfg["key"] in request.content.decode():
        return False
    if kind == "messages":
        return (
            request.headers.get("x-api-key") == cfg["key"]
            and "authorization" not in request.headers
            and body.get("max_tokens") == 128
            and body.get("system") == "Offline."
            and body["messages"][0]["content"] == external.TEST_INPUT
        )
    if request.headers.get("authorization") != "Bearer " + cfg["key"]:
        return False
    if kind == "responses":
        return (
            body.get("input") == external.TEST_INPUT
            and body.get("store") is False
            and body.get("instructions") == "Offline."
            and body.get("max_output_tokens") == 128
        )
    limit = (
        "max_completion_tokens"
        if urlsplit(cfg["base"]).hostname == "api.openai.com"
        else "max_tokens"
    )
    return body.get(limit) == 128 and body.get("messages") == [
        {"role": "system", "content": "Offline."},
        {"role": "user", "content": external.TEST_INPUT},
    ]


async def one_case(cfg, case, expected):
    calls = []

    def respond(request):
        calls.append(validate_request(request, cfg))
        if case == "timeout":
            raise httpx.ReadTimeout("local simulation")
        if case == "large":
            return httpx.Response(200, content=b"!" * 262145)
        if case == "invalid":
            return httpx.Response(200, content=b"not-json")
        if isinstance(case, int):
            return httpx.Response(
                case, text=cfg["key"], headers={"location": "https://invalid.example.org"}
            )
        answer = cfg["key"] if case == "echo" else "OK"
        return httpx.Response(200, json=synthetic(cfg["protocol"], answer, case == "cut"))

    # The transport is a mandatory in-process handler, including on errors.
    output, err = await external.invoke(
        cfg, "Offline.", external.TEST_INPUT, transport=httpx.MockTransport(respond), probe=True
    )
    good = expected in err and not output if expected else (output == "OK" and not err)
    return calls == [True] and good and cfg["key"] not in err


async def check(profile=None):
    if profile is None:
        selected = [
            {
                "label": "Offline",
                "protocol": kind,
                "base": "https://test.example.org/v1",
                "model": "offline-model",
                "timeout": 5,
                "tokens": 512,
            }
            for kind in external.SUFFIXES
        ]
    elif not isinstance(profile, dict) or set(profile) != external.FIELDS - {"key", "id"}:
        raise HTTPException(400, "离线检查只接受不含密钥的模型配置")
    else:
        selected = [profile]
    rows = []
    for sample in selected:
        cfg = external.form({**sample, "key": "offline-credential-only", "id": ""})
        results = []
        for label, (case, expected) in CASES.items():
            ok = await one_case(cfg, case, expected)
            results.append({"label": label, "passed": ok})
        rows.append(
            {
                "protocol": cfg["protocol"],
                "endpoint": cfg["base"] + external.SUFFIXES[cfg["protocol"]],
                "cases": results,
            }
        )
    total = sum(len(r["cases"]) for r in rows)
    passed = sum(c["passed"] for r in rows for c in r["cases"])
    return {"checks": rows, "total": total, "passed": passed, "offline": True}


def attach(app):
    @app.post("/console/lab/protocols")
    async def protocols(request: Request):
        data = await work.body(request)
        if set(data) - {"profile"} or ("profile" in data and data["profile"] is None):
            raise HTTPException(400)
        return await check(data.get("profile"))
