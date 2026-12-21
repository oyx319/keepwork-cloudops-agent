"""Inputs with no evidence must never close an incident."""

import math
from dataclasses import dataclass
from datetime import date
from statistics import mean


@dataclass(frozen=True)
class Finding:
    resource: str
    rule: str
    category: str
    bad: bool
    detail: str


def evaluate(data, policy, today):
    for h in data.get("checks", []):
        status = h["status"]
        if type(status) is not int or type(h["bytes"]) is not int or h["bytes"] < 0:
            raise ValueError("invalid probe result")
        bad = not (200 <= status < 300 and h["bytes"] > 0)
        yield Finding(h["resource"], "http", "health", bad, f"HTTP {status}, {h['bytes']} bytes")
    for x in data.get("signals", []):
        if type(x["bad"]) is not bool or x["rule"] == "http":
            raise ValueError("signal must be bool")
        yield Finding(x["resource"], x["rule"], "health", x["bad"], "异常" if x["bad"] else "正常")
    if "balance" in data:
        b = data["balance"]
        yield Finding(
            "wallet", "low_balance", "cost", b < policy["min_balance"], f"余额 ¥{b / 100:.2f}"
        )
    if "spent" in data:
        b = data["spent"]
        yield Finding(
            "bill", "budget", "cost", b > policy["bill_limit"], f"{data['period']} ¥{b / 100:.2f}"
        )
        prev = data.get("previous")
        if prev is not None and prev > 0:
            growth = b / prev - 1
            yield Finding(
                "bill",
                "trend",
                "cost",
                growth > policy.get("growth", 0.3),
                f"月账期对比 {growth:+.1%}",
            )
    for x in data.get("assets", []):
        if not x.get("expires"):
            continue
        days = (date.fromisoformat(x["expires"][:10]) - today).days
        yield Finding(
            x["resource"],
            "expiry",
            "lifecycle",
            days <= policy.get("expiry_days", 30),
            f"剩余 {days} 天",
        )
    for x in data.get("audit_events", []):
        # Feed one complete observation per resource and rule.
        if x["kind"] == "login":
            if (
                type(x["failures"]) is not int
                or x["failures"] < 0
                or type(x["unrecognized_location"]) is not bool
            ):
                raise ValueError("bad login summary")
            risk = (
                x["failures"] >= policy.get("failed_logins", 5)
                or x["unrecognized_location"] is True
            )
        elif x["kind"] == "privilege":
            if type(x["admin_grant"]) is not bool or type(x["approved"]) is not bool:
                raise ValueError("bad privilege summary")
            risk = x["admin_grant"] is True and x["approved"] is False
        else:
            raise ValueError("unknown audit type")
        yield Finding(
            x["resource"],
            x["kind"],
            "security",
            risk,
            "审计事件触发规则" if risk else "审计复核正常",
        )
    for x in data.get("security", []):
        key = x["kind"]
        if key not in {"login", "privilege", "alert"} or type(x["risk"]) is not bool:
            raise ValueError("security signal")
        yield Finding(
            x["resource"], key, "security", x["risk"], "发现风险" if x["risk"] else "已复核"
        )
    for x in data.get("usage", []):
        seq = x["percent"]
        if not all(math.isfinite(n) and 0 <= n <= 100 for n in seq):
            raise ValueError("invalid utilization")
        insufficient = len(seq) < 14 * 288 or x["interval"] != 300
        yield Finding(
            x["resource"], "insufficient", "optimization", insufficient, f"采样点 {len(seq)}"
        )
        if insufficient:
            continue
        p95 = sorted(seq)[math.ceil(0.95 * len(seq)) - 1]
        projected = (
            mean(seq[-288:]) + 7 * (mean(seq[-288:]) - mean(seq[-14 * 288 : -13 * 288])) / 13
        )
        idle = (
            p95 < 10
            and max(seq) < 30
            and x.get("n_minus_one_safe") is True
            and x.get("requests_checked") is True
        )
        yield Finding(
            x["resource"],
            "idle",
            "optimization",
            idle,
            f"P95 {p95:.1f}% 峰值 {max(seq):.1f}% 仅建议复核降配",
        )
        yield Finding(
            x["resource"],
            "capacity",
            "optimization",
            projected >= 85 or p95 >= 90,
            f"7 天预测 {max(0, projected):.1f}% P95 {p95:.1f}%",
        )
