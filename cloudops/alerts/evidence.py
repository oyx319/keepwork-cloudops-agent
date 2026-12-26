"""Only predetermined, read-only metric queries and attributed observations."""

import json
import math
import re
import time
from dataclasses import dataclass

from .signals import epoch

GUIDES = {
    "workload": (
        "容器与工作负载",
        "健康检查失败可能影响可用副本",
        "检查探针、重启原因和上游依赖，核对最近发布",
    ),
    "memory": ("内存压力", "可能存在工作集增长或容器内存不足", "核对内存曲线、OOM 事件和资源限制"),
    "cpu": ("计算负载", "可能存在请求突增或 CPU 限流", "比对请求量、限流率和副本负载"),
    "disk": (
        "存储水位",
        "剩余容量或写入能力可能不足",
        "检查可用空间、增长速度和写入异常，清理前需审批",
    ),
    "tls": ("证书与 TLS", "证书有效期或握手可能异常", "复核证书链、到期日和最近的证书发布"),
    "probe": (
        "服务可达性",
        "目标服务、探测器或链路可能异常",
        "比对探测成功率、返回码及其他目标的可达性",
    ),
    "latency": (
        "服务时延",
        "端到端耗时可能受依赖或资源瓶颈影响",
        "对照请求分位数、上游耗时和发布记录",
    ),
    "database": ("数据库", "连接、复制或查询性能可能异常", "检查连接水位、慢查询及主从延迟"),
    "traffic": (
        "访问流量",
        "请求分布或错误比例可能异常",
        "交叉核对流量、错误率和用户影响，拦截需审批",
    ),
    "availability": ("可用性", "采集链路或服务可能不可达", "核对目标存活、探测器和服务端点"),
    "other": ("运行状态", "目前只有告警信号，根因尚未确认", "核查原告警详情、监控曲线和近期变更"),
}


@dataclass(frozen=True)
class Check:
    text: str
    # True means an independent measurement supports recovery.
    healthy: bool | None = None
    code: str = "unknown"
    sample_at: int = 0


class Inspector:
    def __init__(self, clients, now, budget=36):
        self.clients = clients
        self.now = now
        self.rules = {}
        self.budget = budget
        self.until = time.monotonic() + 15
        self.unavailable = set()
        self.proof = 0

    def measured(self, timestamp):
        self.proof = min(self.proof or int(timestamp), int(timestamp))

    def rule_set(self, service):
        if service not in self.rules:
            self.rules[service] = []
            data = self.clients.fetch(self.clients.urls[service] + "/api/v1/rules?type=alert")
            if data.get("status") != "success" or data.get("warnings"):
                raise ValueError("invalid rules")
            self.rules[service] = [
                r for g in data["data"]["groups"] for r in g["rules"] if r["type"] == "alerting"
            ]
        return self.rules[service]

    def rule_health(self, signal):
        labels = signal.selector
        name = labels.get("alertname")
        if not name:
            return None
        services = ["metrics"]
        if "probes" in self.clients.urls:
            services.append("probes")
        # A name can appear in two rule sets. Never infer recovery from a live
        # rule on the wrong Prometheus.
        known = self.clients.prometheus_names
        if labels.get("prometheus"):
            matches = [
                key
                for key, value in known.items()
                if value == labels["prometheus"] and key in services
            ]
            if not matches:
                return None
            services = matches
        elif name.startswith("Blackbox"):
            services = ["probes"]
        evaluated = False
        for service in services:
            rules = self.rule_set(service)
            if not rules:
                return None
            for r in rules:
                if r["name"] != name:
                    continue
                if (
                    r.get("health") != "ok"
                    or not -60 <= self.now - epoch(r["lastEvaluation"]) <= 180
                    or r["state"] not in ("inactive", "pending", "firing")
                ):
                    return None
                self.measured(epoch(r["lastEvaluation"]))
                evaluated = True
                if r["state"] == "inactive":
                    continue
                # Other instances can still fire for the same rule.
                alerts = r["alerts"]
                if not alerts:
                    return None
                for a in alerts:
                    if all(
                        a["labels"].get(k) == v
                        for k, v in labels.items()
                        if k not in ("prometheus", "alertname")
                    ):
                        return False
        return True if evaluated else None

    def value(self, service, expression):
        if self.budget <= 0 or service in self.unavailable or time.monotonic() >= self.until:
            return None
        self.budget -= 1
        try:
            rows = self.clients.query(service, expression)
        except (RuntimeError, ValueError, OSError, KeyError, TypeError):
            self.unavailable.add(service)
            return None
        if len(rows) != 1:
            return None
        stamp, value = rows[0]["value"]
        number = float(value)
        if not math.isfinite(number) or not -60 <= self.now - float(stamp) <= 180:
            return None
        return number

    def gauge(self, service, metric):
        sample = self.value(service, "timestamp(" + metric + ")")
        if sample is None or not -60 <= self.now - sample <= 180:
            return None
        self.measured(sample)
        return self.value(service, metric)

    def inspect(self, signal, absent=False):
        self.proof = 0
        if signal.source == "keep":
            if signal.status == "resolved":
                return Check("Keep 已明确回报恢复", True, "resolved")
            return Check("Keep 仍记录告警，等待上游明确恢复", False, "firing")
        labels = signal.selector

        def select(*keys):
            return (
                "{"
                + ",".join(k + "=" + json.dumps(labels[k], ensure_ascii=False) for k in keys)
                + "}"
            )

        try:
            name = labels.get("alertname", "")
            if (
                "pod" in labels
                and "namespace" in labels
                and (signal.event or signal.category in ("workload", "memory"))
            ):
                if "container" in labels:
                    match = select("namespace", "pod", "container")
                    metric = "kube_pod_container_status_ready" + match
                else:
                    match = select("namespace", "pod")
                    metric = "kube_pod_status_ready" + match[:-1] + ',condition="true"}'
                ready = self.gauge("metrics", metric)
                if ready in (0, 1):
                    restarts = self.value(
                        "metrics",
                        "sum(increase(kube_pod_container_status_restarts_total" + match + "[15m]))",
                    )
                    note = "容器当前就绪" if ready else "容器当前未就绪"
                    if restarts is not None and 0 <= restarts <= 100000:
                        note += f"，近 15 分钟重启约 {round(restarts)} 次"
                    qualifies = ready == 1
                    if absent and not signal.event and qualifies:
                        qualifies = self.rule_health(signal)
                    dependency = self.dependency(labels) if signal.event and signal.hint else ""
                    return Check(
                        note + dependency,
                        qualifies,
                        "downstream" if dependency else ("ready" if ready else "not_ready"),
                        self.proof,
                    )
                if signal.event:
                    return Check("原容器缺少新鲜就绪样本，可能已被替换")
            if name.startswith("Blackbox") and "job" in labels and "instance" in labels:
                match = select("job", "instance")
                ok = self.gauge("probes", "probe_success" + match)
                if ok in (0, 1):
                    note = "最新探测成功" if ok else "最新探测失败"
                    code = self.value("probes", "probe_http_status_code" + match)
                    latency = self.value("probes", "probe_duration_seconds" + match)
                    if code is not None and 100 <= code < 600:
                        note += f"，HTTP {int(code)}"
                    if latency is not None and 0 <= latency < 3600:
                        note += f"，耗时 {latency:.2f} 秒"
                    healthy = self.rule_health(signal) if ok and absent else bool(ok)
                    return Check(note, healthy, "probe_ok" if ok else "probe_failed", self.proof)
                return Check("暂无新鲜探测样本，不能判定目标恢复")
            if signal.event:
                return Check("事件通道未提供可独立复核的指标")
            result = self.rule_health(signal)
            if result is False:
                return Check("Prometheus 同一规则仍处于触发或等待状态", False, "firing")
            if result:
                return Check(
                    "Prometheus 最近一次正常评估未命中同一目标", True, "inactive", self.proof
                )
        except (
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            ArithmeticError,
            OSError,
            RuntimeError,
        ):
            pass
        return Check("关联指标不足，继续跟踪原始告警")

    def dependency(self, labels):
        """An optional correlation, never proof of a cause or of recovery."""
        service = getattr(self.clients, "mesh", None)
        if (
            not service
            or self.budget <= 0
            or service in self.unavailable
            or time.monotonic() >= self.until
        ):
            return ""
        self.budget -= 1
        try:
            query = (
                "topk(1, sum by (destination_service_name, response_code) "
                '(increase(istio_requests_total{reporter="source",kubernetes_pod_name='
                + json.dumps(labels["pod"])
                + ",kubernetes_namespace="
                + json.dumps(labels["namespace"])
                + ',response_code=~"5.."}[3m]))) > 0'
            )
            rows = self.clients.query(service, query)
            if len(rows) != 1:
                return ""
            row = rows[0]
            stamp, num = row["value"]
            code = row["metric"]["response_code"]
            if (
                not -60 <= self.now - float(stamp) <= 180
                or not 1 <= float(num) <= 1000000000
                or not re.fullmatch("5[0-9]{2}", code)
            ):
                return ""
            target = self.clients.aliases.get(
                row["metric"]["destination_service_name"], "某下游服务"
            )
            return f"。近 3 分钟该副本请求 {target} 时约有 {round(float(num))} 次 HTTP {code}，需交叉核实"
        except (RuntimeError, ValueError, KeyError, TypeError, IndexError, OSError):
            self.unavailable.add(service)
            return ""
