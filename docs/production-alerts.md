# 生产告警监听与钉钉报告

如果只需部署可视化后台，请使用[HTTPS 后台部署手册](production-console.md)。后台不依赖本页的工作负载或通知凭据。

[整体架构](architecture.md) · [告警状态与模拟案例](architecture.md#生产告警的生命周期) · [独立审批服务](operations.md)

`python -m cloudops.alerts` 在监控内网独立运行，默认每 30 秒检查一次。它不接收群指令，不修改 Alertmanager 路由、Keep 状态或云资源。遇到需要重启、扩缩容、删除、切流或产生费用的操作，值班人员沿用原审批入口。PC 后台、云采集器和企业机器人单聊的权限保持不变。

## 值班人员会收到什么

一次新故障使用同一个编号。第一份消息包含级别、触发时间、告警来源、资源短名或代号、实际观测、待验证的原因和建议。后续消息分为以下几种。

| 情形 | 群内结果 |
| --- | --- |
| 上游明确恢复，复核通过 | 报告已恢复，附复测结果和观察时长 |
| 5 分钟后仍触发或证据不足 | 提醒值班人员复核，同一事件只提醒一次，继续跟踪恢复 |
| 严重度升高 | 追加升级通知 |
| 已有审批或执行记录发生变化 | 报告待审批、被拒绝、过期、跳过、成功或失败。执行成功仍需复核监控 |

当第一份新鲜恢复样本恰好出现在提醒窗口时，最多多等 90 秒以确认第二个样本。已确认的恢复会取代尚未发送的超时提醒。值班员可按消息中的时间、服务短名和告警类型到原监控系统复核。编号以 A 开头表示 Alertmanager，以 K 开头表示 Keep。

同级、同类的普通探针通知会预留 30 秒合并时间，一张卡片最多合并 5 项，每个副本仍有独立编号。P1 不等待合并。复测结果只描述被告警的目标状态，下游服务仍有错误时会单独标注。

## 数据来源与判定

- 接入专用的生产 [Alertmanager v2](https://github.com/prometheus/alertmanager/blob/v0.21.0/api/v2/openapi.yaml) 地址。只读取告警快照，同时识别静默、抑制和未处理状态。跳过心跳、审计、已识别的非生产环境及费用预算类告警。相同容器的重复探针事件合并成一次故障，不合并不同 Pod。不同副本单独复测。
- Keep 接入前应通过 `/v2/openapi.json` 核对查询字段和分页契约。使用只读查询 `POST /v2/alerts/query`，按 `lastReceived` 降序翻页。显式生产标签或已核实的账号与资源配对才可进入。开发、测试等标签优先排除。带 Prometheus 来源标记的镜像通知由 Alertmanager 负责。首次成功抓取建立各自的静默基线，已有告警的后续解除也不补发。
- 既有编排桥仅使用 `GET /v1/tasks`。只采信时间不早于本次触发、且 Keep 指纹或生产集群与具体目标匹配的状态。无匹配就不宣称执行过变更。这里不触发旧工作流，也不会把旧事件重新送入自愈队列。
- 复核使用 [Prometheus HTTP API](https://prometheus.io/docs/prometheus/latest/querying/api/)。探针事件复查就绪状态和重启计数，黑盒复查成功率、HTTP 状态和探测耗时，其他指标告警核对所属规则的评估时间、健康状态及同一目标。告警连续离开有效快照，且两次复测有不同的新鲜健康样本，才能报恢复。Keep 需要两次成功查询明确返回 `resolved`。失联、缺样、删除、静默和单独的执行回执不能证明恢复。
- 模型接收类别、等级、受控的探针类型和数值观测，从预设假设中选择一个。不会向模型转发原始注解、主机地址、上传链接、命令或凭据。输出不符合约定、超时或超出请求额度时，报告使用“规则初判”。模型不能改变告警状态或执行操作。
- 可选的 `mesh_source` 指向 `metrics` 或 `probes` 中的一个，在探针异常时按命名空间、Pod 和来源端筛选 `istio_requests_total`，取三分钟增量最高的下游 5xx。`dependency_aliases` 将内部服务名映射到经批准的展示简称，未知目标统一显示为“某下游服务”。指标只能提供相关线索，不参与恢复判定。
- 轮询存在采样窗口。两次采样之间触发又解除、且未被采到触发状态的信号可能不生成报告。原有直接告警通道继续承担即时通知。没有生产归属的资源要先核实，不要按账号整体推断生产身份。

## 配置和凭据

复制 [示例](../deploy/alerts.example.json) 到 Git 忽略的 `local/alerts.local.json`。所有地址、模型和关键词都是占位。`alertmanager` 和 `metrics` 必填，按需保留 `probes`、`keep`、`holmes` 与 `bridge`。`prometheus_names` 填各 Prometheus 的真实外部标签 `prometheus`，避免跨集群验证同名规则。`production_resources` 的元素为 `cloudops.alerts.signals.digest(account,resource_id)` 的返回值，其中账号、资源 ID 须与上游标签逐字一致。资产映射留在受限运行配置。

钉钉使用[群自定义机器人](https://open.dingtalk.com/document/robots/custom-robot-access)。`keyword` 填实际安全关键词，标题和正文同时包含它。只允许官方 HTTPS 机器人地址，禁止重定向，不进行群内测试。机器人、Keep、模型与执行器使用已有的受控 Secret，按需只读投影下列文件。

| 文件名 | 用途 |
| --- | --- |
| `DINGTALK_WEBHOOK_URL` | 群机器人地址，包含敏感访问令牌 |
| `DINGTALK_WEBHOOK_SECRET` | 仅在启用加签时挂载，默认启用 |
| `KEEP_API_KEY` | Keep 告警查询 |
| `HOLMES_API_KEY` | 读取模型名称和请求脱敏归因 |
| `BRIDGE_TOKEN` | 查询现有任务结果 |

不向新 Pod 注入云账号密钥、集群管理令牌或完整的环境变量集合。优先使用只读接口凭据与 HTTPS。内网明文传输限于受控的集群服务或私网监控端点，按部署网络隔离出口。挂载现有 Secret 不会自动为 etcd 开启加密，管理员需核对 [Kubernetes Secret 权限与静态加密](https://kubernetes.io/docs/concepts/configuration/secret/)。不要将 Secret 内容复制进 ConfigMap、镜像、Git、聊天或命令行。若令牌意外披露，应安排轮换，并同步所有使用同一机器人的原有服务。

## 构建、预检和上线

使用 Linux 容器和 Python 3.12。从仓库根目录操作。预检与正式进程使用同一份镜像。以下命令假定已核实当前 Kubernetes 上下文、命名空间、存储类、Secret 和目标节点。

```sh
IMAGE=cloudops-production-alerts:$(git rev-parse HEAD)
docker build -f deploy/alerts.Dockerfile -t "$IMAGE" .
docker run --rm -i --read-only --network none --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /state:rw,noexec,nosuid,uid=10001,gid=10001,mode=0700 \
  --entrypoint python "$IMAGE" - < deploy/verify_alerts.py
```

按发布流程将同一镜像预置到可调度节点，比较镜像 ID。清单设置 `imagePullPolicy: Never`。若有多个节点，确认持久卷与镜像的节点覆盖。Actions 仅进行离线验证，不读取生产 Secret，也不自动发布到生产。

```sh
NS=operations
generate_manifest() {
  python deploy/alert_manifest.py --namespace "$NS" --image "$IMAGE" \
    --secret alert-credentials --storage local --config local/alerts.local.json "$@"
}
generate_manifest | kubectl apply --dry-run=server -f -
generate_manifest | kubectl apply -f -
CHECK_JOB=$(generate_manifest | python -c "import sys,json; print(json.load(sys.stdin)['items'][-1]['metadata']['name'])")
kubectl -n "$NS" wait --for=condition=complete --timeout=180s job/"$CHECK_JOB"
kubectl -n "$NS" logs job/"$CHECK_JOB"
```

检查预检 Job 成功、告警源计数、规则健康、模型可用和本地机器人参数校验。`--consult` 可额外请求一次现场脱敏归因，可能产生模型调用费。两种预检都不会发送群消息。`validated_locally` 只验证格式与凭据可读性，不能代替真实钉钉回执。

确认生产群与值班范围后，把受控配置中的 `notify` 改为 `true`，再显式传 `--live`。部署只包含一个不可变配置、一个独立的 256 MiB 单写持久卷和一个单副本 Deployment。无 Service、Ingress、RBAC 或宿主目录挂载。[容器安全上下文](https://kubernetes.io/docs/tasks/configure-pod-container/security-context/)要求非 root、只读根文件系统、禁用权限提升并移除全部 capabilities。

```sh
generate_manifest --live | kubectl apply --dry-run=server -f -
generate_manifest --live | kubectl apply -f -
kubectl -n "$NS" rollout status deployment/cloudops-alerts
kubectl -n "$NS" exec deploy/cloudops-alerts -- python -m cloudops.alerts status
```

## 故障排查和回退

`messages` 以单个事件的通知记录为单位。`checks.acked_cards` 统计获得成功回执的实际卡片数，合并后可能少于成功记录数。清理 30 天前的记录时不会重置累计卡片数。

- `status` 只返回采集时刻、计数、通知编号和响应码。`ready` 要求心跳和已配置的告警源在 180 秒内成功刷新。`alive` 仅检查主循环心跳，外部故障不会触发无限重启。`observe` 仅做一次本地观察，使用独立目录，不与正式投递共用数据库。
- `sent` 表示钉钉 HTTP 200 且业务码为整数 0，不能证明群成员已读。`blocked` 需要复核机器人、关键词、签名和访问范围。`pending` 用于限流和可重试失败，最多尝试五次。网络结果不确定或发送中崩溃记为 `unknown`，优先在群里按编号核实，防止重复投递。单进程每分钟最多尝试六条，每轮最多三条，待发超过 30 分钟作废。发送记录保留 30 天，关闭的事件保留 7 天。
- 若某个告警源不可用，暂缓发送该源待处理的消息，另一来源继续。上游缺少证据时提醒人工复核，不自动改动生产。请限制持久卷权限并备份，里面含用于复测的内部标签和报告。
- 暂停独立监听可执行 `kubectl -n "$NS" scale deployment/cloudops-alerts --replicas=0`。回退用 `kubectl -n "$NS" rollout undo deployment/cloudops-alerts`，先确认前一镜像、配置与数据库兼容。再次检查 `rollout status`、两个基线时间和通知记录。保留状态卷，勿删除原告警服务或通过清空数据库重发。
