"""Strict, environment-aware projection of Alertmanager v2 and Keep alerts."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime

PRODUCTION = {"pro", "prod", "production", "生产", "生产环境"}
SKIP = {"watchdog", "deadmansswitch", "infoinhibitor", "heartbeat"}
TEST = re.compile(
    r"(?:^|[^a-z])(dev(elopment)?|stag(e|ing)|test(ing)?|qa|sandbox|uat|demo)(?:[^a-z]|$)|测试|开发环境|预发",
    re.I,
)
COST = re.compile(
    r"billing|accountbalance|cost|budget|payment|credit|费用|欠费|金额|余额|账单|预算|充值|消费|扣费|资费",
    re.I,
)
RESOURCE = re.compile(r"[a-z][a-z0-9-]{0,45}\Z")
RULE = re.compile(r"[A-Z][A-Za-z0-9]{2,63}\Z")
PROTECTED = re.compile(
    r"token|secret|password|passwd|credent|api[-_]?key|private|access[-_]?key|[a-f0-9]{16}", re.I
)
SOURCES = {"am", "keep"}


def digest(*parts):
    return hashlib.sha256(
        json.dumps(parts, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()[:24]


def epoch(value):
    if not isinstance(value, str):
        raise ValueError("expected timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("time zone missing")
    return int(parsed.timestamp())


def resource_keys(labels):
    account = labels.get("account")
    if not account:
        return set()
    return {digest(account, labels[k]) for k in ("resource_id", "instance_id") if labels.get(k)}


def mirror_link(labels):
    """Strong join only for production AM alerts mirrored into a shared Keep."""
    if not isinstance(labels, dict) or not all(isinstance(v, str) for v in labels.values()):
        return ""
    env = labels.get("env", labels.get("environment", "")).lower()
    if env not in PRODUCTION or not labels.get("alertname") or not labels.get("cluster"):
        return ""
    if not any(labels.get(k) for k in ("instance", "pod", "job_name", "deployment", "node")):
        return ""
    return digest(
        "mirror",
        {
            k: labels.get(k)
            for k in (
                "cluster",
                "alertname",
                "prometheus",
                "job",
                "namespace",
                "instance",
                "pod",
                "container",
                "job_name",
                "deployment",
                "node",
            )
        },
    )


def kind(name, labels):
    context = " ".join(
        [name] + [labels.get(k, "") for k in ("category", "alerttype", "diag_item", "policy_type")]
    ).lower()
    for code, pattern in (
        ("tls", r"cert|ssl|tls|证书"),
        ("latency", r"latency|delayed|slow|duration|响应时间|耗时|慢查询"),
        ("probe", r"blackbox|probe|探测|连通性"),
        ("memory", r"memory|oom|内存"),
        ("disk", r"disk|filesystem|persistentvolume|磁盘|空间"),
        ("cpu", r"cpu|throttl"),
        ("workload", r"pod|container|deployment|statefulset|daemonset|kubejob|cronjob|容器|副本"),
        ("database", r"mysql|cdb|redis|dbbrain|postgres|数据库|主从|复制"),
        ("traffic", r"flood|access|nginx|security|流量|访问|安全"),
        ("availability", r"down|unavailable|availability|不可用|异常停机"),
    ):
        if re.search(pattern, context):
            return code
    return "other"


@dataclass(frozen=True)
class Signal:
    source: str
    key: str
    start: int
    seen: int
    status: str
    category: str
    title: str
    target: str
    level: int
    selector: dict = field(default_factory=dict)
    event: bool = False
    hint: str = ""
    count: int = 1
    # Used to bind a trusted executor's status, never sent to chat.
    link: str = ""


def project(raw, source, now, approved=()):
    if source not in SOURCES or not isinstance(raw, dict):
        raise ValueError("invalid alert")
    labels = raw.get("labels")
    if not isinstance(labels, dict) or not all(isinstance(v, str) for v in labels.values()):
        raise ValueError("invalid labels")
    name = labels.get("alertname") or raw.get("name")
    if not name or not isinstance(name, str) or len(name) > 512:
        raise ValueError("invalid alert name")
    if name.lower() in SKIP or labels.get("alerttype") == "auditing":
        return None
    envs = {labels[k].lower().strip() for k in ("env", "environment") if labels.get(k)}
    if source == "keep" and raw.get("environment") not in (None, "", "unknown"):
        envs.add(str(raw["environment"]).lower().strip())
    if envs - PRODUCTION:
        return None
    scope = " ".join(
        labels.get(k, "")
        for k in (
            "cluster",
            "namespace",
            "service",
            "resource_name",
            "instance_name",
            "job",
            "pod",
            "container",
            "host",
            "instance",
            "policy_name",
        )
    )
    if TEST.search(scope + " " + name) or COST.search(
        scope + " " + name + " " + labels.get("category", "")
    ):
        return None
    provider = labels.get("source", "")
    if source == "keep":
        # AM owns its notifications. Keep also contains copies from non-production AMs.
        if labels.get("prometheus") or labels.get("alert_group") == "blackbox":
            return None
        if not envs and not resource_keys(labels).intersection(approved):
            return None
        seen = epoch(raw["lastReceived"])
        if seen > now + 90:
            raise ValueError("future alert")
        original = (
            raw.get("firingStartTimeSinceLastResolved")
            or raw.get("firingStartTime")
            or raw.get("startsAt")
        )
        start = min(seen, epoch(original)) if original else seen
        status = raw["status"]
        if any(raw.get(k) for k in ("dismissed", "deleted", "isNoisy")) or status in (
            "suppressed",
            "dismissed",
            "deleted",
            "muted",
            "pending",
        ):
            status = "muted"
        if status not in ("muted", "firing", "resolved"):
            return None
        fp = raw.get("fingerprint")
        if not isinstance(fp, str) or not fp or len(fp) > 512:
            raise ValueError("missing fingerprint")
        key = digest("keep", fp)
        event = False
    else:
        start = epoch(raw["startsAt"])
        if start > now + 90:
            raise ValueError("future alert")
        seen = now
        state = raw["status"]
        if not isinstance(state, dict) or state.get("state") not in (
            "active",
            "suppressed",
            "unprocessed",
        ):
            raise ValueError("invalid AM state")
        status = (
            "firing"
            if state["state"] == "active"
            and not state.get("silencedBy")
            and not state.get("inhibitedBy")
            else "muted"
        )
        if raw.get("endsAt") and epoch(raw["endsAt"]) <= now:
            return None
        event = labels.get("alerttype") == "event"
        # Repeated probes within one pod share a case. A different replica must
        # pass its own independent readiness check before it can recover.
        if event and labels.get("container") and labels.get("pod"):
            key = digest("event", name, labels.get("namespace"), labels["container"], labels["pod"])
        else:
            key = digest(
                "am",
                {
                    k: v
                    for k, v in labels.items()
                    if k not in ("severity", "priority", "prometheus_replica", "replica")
                },
            )
    category = kind(name, labels)
    level = {
        "critical": 1,
        "fatal": 1,
        "p0": 1,
        "p1": 1,
        "high": 1,
        "info": 3,
        "low": 3,
        "p3": 3,
    }.get(str(labels.get("severity") or raw.get("severity") or labels.get("priority")).lower(), 2)
    selector = {}
    if source == "am":
        # No URL from an alert is ever dereferenced. Values only enter quoted PromQL literals.
        for k in (
            "namespace",
            "pod",
            "container",
            "job",
            "instance",
            "deployment",
            "statefulset",
            "node",
            "persistentvolumeclaim",
            "job_name",
            "alertname",
            "prometheus",
        ):
            v = labels.get(k, "")
            if (
                v
                and len(v) <= 256
                and not re.search(r'[\x00-\x1f?#@\\"]', v)
                and not PROTECTED.search(v)
            ):
                selector[k] = v
    target = "资源 " + digest(key)[:8]
    for k in ("container", "deployment", "statefulset", "job_name", "service", "job"):
        slug = labels.get(k, "")
        if (
            RESOURCE.fullmatch(slug)
            and not PROTECTED.search(slug)
            and slug not in ("blackbox", "kubernetes", "default")
        ):
            target = slug + " · " + digest(key)[:6]
            break
    if RULE.fullmatch(name) and not PROTECTED.search(name):
        title = name
    else:
        title = {"tcop": "腾讯云监控", "dbbrain": "数据库诊断"}.get(provider, "监控告警")
    hint = ""
    if event:
        note = str((raw.get("annotations") or {}).get("message", ""))[:640].lower()
        if "probe failed" in note:
            hint = (
                "存活探针"
                if "liveness" in note
                else ("就绪探针" if "readiness" in note else "健康探针")
            )
            hint += "超时" if "timeout" in note or "deadline exceeded" in note else "失败"
            code = re.search(r"(?:status\s*code|http status)\s*[:= ]\s*([1-5]\d\d)\b", note)
            if code:
                hint += " · HTTP " + code[1]
    return Signal(
        source,
        key,
        start,
        seen,
        status,
        category,
        title,
        target,
        level,
        selector,
        event,
        hint,
        link=digest(raw["fingerprint"]) if source == "keep" else mirror_link(labels),
    )
