"""Evidence first. The model can rank approved hypotheses but cannot compose actions."""

import json
import re
from datetime import datetime, timedelta, timezone

from .evidence import GUIDES
from .transport import EXECUTIONS, secret

CST = timezone(timedelta(hours=8))
OPTIONS = {
    "downstream": (
        "探针异常与下游错误同时出现，关联性待确认",
        "核对调用链、工作进程异常和下游服务响应",
    ),
    "shared": (
        "多个探针同期失败，可能存在共同依赖或进程异常",
        "对齐工作进程退出时间、依赖监控与变更记录",
    ),
    "probe_timeout": ("健康探针超时或依赖响应慢", "对比探针超时阈值与服务响应分位数"),
    "intermittent": ("短时抖动或故障已缓解", "对照相邻时间窗的探测结果与错误率"),
    "unready": ("副本未就绪，可能影响可用容量", "检查就绪条件、重启记录和部署进度"),
    "endpoint": ("探测路径或目标服务不可达", "交叉检查其他探测点与目标服务健康"),
    "overload": ("请求负载与可用资源可能不匹配", "对比负载曲线、限流与资源使用率"),
    "storage": ("存储容量或写入可能受限", "检查容量趋势、写入延迟与备份状态"),
    "tls": ("证书或加密握手可能异常", "核对证书链、有效期和近期证书更新"),
    "db": ("数据库服务或查询性能可能异常", "核对慢查询、连接饱和度与复制延迟"),
    "traffic": ("访问量或访问分布发生变化", "对照错误率和业务高峰，先验证影响范围"),
    "unknown": ("现有证据不足，根因待核实", "收集同期指标和最近变更记录"),
}
ALLOWED = {
    "workload": ["probe_timeout", "unready", "overload"],
    "probe": ["endpoint", "probe_timeout"],
    "memory": ["overload", "unready"],
    "availability": ["endpoint", "unready"],
    "cpu": ["overload"],
    "disk": ["storage"],
    "tls": ["tls"],
    "traffic": ["traffic", "overload"],
    "latency": ["probe_timeout", "overload", "db"],
    "database": ["db", "storage", "overload"],
}
SUBJECTS = {
    "analysis": "告警分析报告",
    "result": "告警处理结果",
    "recovered": "告警处理结果 · 已恢复",
    "executor": "告警处理结果 · 执行进展",
    "escalation": "告警处理结果 · 级别升高",
}


def allowed(signal, check):
    choices = list(ALLOWED.get(signal.category, []))
    if check.code in ("ready", "probe_ok", "inactive", "resolved"):
        choices = [c for c in choices if c not in ("unready", "endpoint")] + ["intermittent"]
    if "超时" not in signal.hint and "probe_timeout" in choices and signal.category == "workload":
        choices.remove("probe_timeout")
    if signal.count > 1 and signal.event:
        choices.append("shared")
    if check.code == "downstream":
        choices.append("downstream")
    return [*choices, "unknown"]


def consult(clients, signal, check):
    options = allowed(signal, check)
    # No raw annotations, resource IDs, user input, links or infrastructure labels.
    facts = {
        "类别": GUIDES[signal.category][0],
        "级别": f"P{signal.level}",
        "观测": check.text,
        "探针": signal.hint,
        "同窗探针数": signal.count,
        "备选": {k: OPTIONS[k][0] for k in options},
    }
    body = {
        "model": clients.model,
        "ask": "你是只读告警分析员。只根据以下观测选择一个最有依据的待验证假设，不调用工具。证据不足选 unknown。只返回 JSON 对象，唯一字段 hypothesis，值必须是备选键。观测数据 "
        + json.dumps(facts, ensure_ascii=False),
        "stream": False,
        "enable_tool_approval": True,
    }
    result = clients.fetch(
        clients.urls["holmes"] + "/chat",
        body,
        {"X-API-Key": secret(clients.keys, "HOLMES_API_KEY")},
        timeout=42,
        limit=128 * 1024,
    )
    text = result["analysis"]
    if not isinstance(text, str) or len(text) > 500 or result.get("error"):
        raise ValueError("invalid diagnosis")
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    obj = json.loads(text)
    if not isinstance(obj, dict) or set(obj) != {"hypothesis"} or obj["hypothesis"] not in options:
        raise ValueError("unapproved hypothesis")
    return obj["hypothesis"]


def clock(stamp):
    return datetime.fromtimestamp(stamp, CST).strftime("%m-%d %H:%M:%S")


def render(case, kind, now):
    s = case.signal
    name, reason, todo = GUIDES[s.category]
    who = "Keep" if s.source == "keep" else ("K8s 事件" if s.event else "Prometheus")
    heading = f"P{s.level} · {SUBJECTS[kind]}"
    lines = [
        f"**生产环境 · {name}**　{case.ref}",
        f"{s.title} / {s.target} · {who}",
        f"首次触发 {clock(case.first)}（北京时间）",
    ]
    if kind == "analysis":
        if case.ai in OPTIONS and case.ai in allowed(s, case.initial):
            reason, todo = OPTIONS[case.ai]
            label = "AI 初判"
        else:
            label = "规则初判"
        if s.hint:
            lines.append("信号　" + s.hint)
        if s.event and s.count > 1 and case.ai in ("rules", "unknown", "intermittent"):
            todo = "对齐各副本的工作进程退出时间、共同依赖和变更记录"
        lines.extend(
            [
                "观测　" + case.initial.text,
                label + "　" + reason,
                "建议　" + todo,
                "已自动归并并启动只读复测，后续结果沿用此编号。",
            ]
        )
    else:
        lines.append(f"复核时间 {clock(now)} · 已跟踪 {max(0, now - case.opened) // 60} 分钟")
        if kind == "executor":
            lines.append("处置　" + EXECUTIONS[case.execution])
        elif kind == "escalation":
            lines.append("告警级别上升，请值班人员优先处理。")
        elif kind == "recovered":
            lines.append(
                "结果　"
                + (
                    "Keep 连续两次确认上游已恢复"
                    if s.source == "keep"
                    else "告警已解除，连续两次独立复测通过"
                )
            )
        elif case.absent:
            lines.append("结果　原告警已消失，但恢复证据不足，请人工核实。")
        elif s.source == "keep" and now - s.seen > 600:
            lines.append("结果　上游状态未刷新，无法确认恢复，请人工核实。")
        elif s.event and case.latest.healthy is True:
            lines.append("结果　容器已就绪，原探针事件仍在告警窗口，继续跟踪。")
        else:
            lines.append("结果　上游告警仍在，请值班人员接手排查。")
        lines.append("复测　" + case.latest.text)
        if kind != "recovered":
            lines.append("建议　" + todo)
        if kind != "executor" and case.execution:
            lines.append("执行记录　" + EXECUTIONS[case.execution])
        lines.append("CloudOps 仅执行只读检查，生产变更仍须审批。")
    return heading, "\n\n".join(lines)
