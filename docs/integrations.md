# 接入范围与数据契约

下文介绍[独立服务](architecture.md#受控变更与预算审批)的数据源。PC 后台的采集范围见[四个只读账号](pc-console.md#四个只读账号)。

`cloud-a`、`cloud-b` 和 `prod` 均为示例值。请替换为已核实的账号标识与环境，不能根据账号别名推断生产归属。同一账号跨多个地域或环境时，应分别配置资源采集范围，避免重复统计同一份账单。

| 来源 | 实现 | 待联调或局限 |
| --- | --- | --- |
| 腾讯云 | 独立凭据调用 Billing 余额、按支付方式汇总和分页 CVM 实例清单，读取到期时间。配置 always_on 才按运行状态告警 | 复核付款账号、账期、地域、分页及长期停机例外。未接入的产品通过指标或清单补充 |
| 火山引擎 | Billing 账户可用余额、按产品汇总的月度应付额及 ECS 列表 | 使用人民币账号，复核折扣、账期、地区与 API 权限。无日账单推断 |
| 七牛云 | 余额、当月概览、前一日 CDN 流量与 HTTP 文件检测 | billing-api 金额按项目资料中的一亿分之一元换算。上线前对照控制台。流量原始结果保存在本地采样摘要 |
| Keep 与现有执行器 | 读取配置端点的事件，匹配原审批记录。可显式允许提交已核实的诊断任务 | 需验证部署版本、事件字段映射、工作流及原审批角色 |
| Prometheus | 瞬时阈值查询、14 天范围查询，覆盖容器、数据库等 | 查询须限定资源并返回单一序列，利用率以 0 至 100 计 |
| [生产告警监听](production-alerts.md) | 独立读取 Alertmanager v2、Keep 分页告警和已有执行器结果，使用 Prometheus 复测，按需接入 HolmesGPT 辅助归因 | 需要核对生产范围、可选的资产映射和群机器人关键词，默认不发消息 |
| 安全和生命周期 | 按账号导入已授权审计摘要、安全事件和资产清单 | 不直接扫描 IAM、漏洞或域名注册商，缺少来源须配置上游导出 |

余额和消费均转换为整数分。仅比较相邻月度的最近快照，未结算月份的差异需要人工核对。账单费用阈值与变更新增预算分别管理。不要横向累加不同厂商的原价、应付和现金支出并当作最终财务结算。

## 数据源样例

将需要的条目加入对应账号的 sources 对象。接口凭据字段填写环境变量名。每个账号的每个资源和规则应只有一个权威数据源。采集成功按 every 秒重查，默认 300 秒，最短 15 秒。采集失败会产生 coverage 事件，超过两倍周期仍无成功结果时健康检查也会降级。

```json
{
  "database": {"type":"prometheus","url":"https://metrics.example.invalid","token":"PROM_TOKEN","resource":"db","query":"max(up{job=\"db\"} == bool 0)","rule":"db_down","threshold":1,"every":60},
  "cpu": {"type":"prometheus","url":"https://metrics.example.invalid","token":"PROM_TOKEN","resource":"node-a","history":true,"query":"node_cpu_used_percent{node=\"a\"}","every":3600},
  "keep": {"type":"keep","url":"https://keep.example.invalid/incidents","token":"KEEP_API_KEY","ids":["case-id"],"every":60},
  "assets": {"type":"feed","file":"/app/runtime/assets.json","max_age":3600,"every":300}
}
```

Keep 读取列表或带 items 的对象，按 ids 过滤，每项含 id 和 status，状态为 firing 或 resolved。若现网字段不同，由上游导出端映射。未返回的事件不推定为恢复。导入 feed 也支持 HTTPS URL 和 Bearer token 变量名。将下例中的 at 替换为实际采集的 Unix 秒，不能只修改时间掩盖旧数据。

```json
{
  "account":"cloud-a","env":"prod","at":0,
  "data":{
    "assets":[{"resource":"domain-A","expires":"2030-02-01"},{"resource":"tls-B","expires":"2030-01-20"}],
    "audit_events":[{"resource":"identity-A","kind":"login","failures":6,"unrecognized_location":true},{"resource":"identity-B","kind":"privilege","admin_grant":true,"approved":false}],
    "security":[{"resource":"bucket-A","kind":"alert","risk":true}],
    "signals":[{"resource":"database-A","rule":"replica_lag","bad":true}]
  }
}
```

仅使用去标识化资源别名。上游按采集窗口统计失败次数，默认 5 次或非常用地点触发异常。管理员授权缺少审批时触发提权告警。应显式发送恢复状态。未配置的数据源不参与健康评分，正式接入前须逐个清点覆盖范围。

优化模块要求 5 分钟间隔、至少 4032 个点。使用首日与末日均值计算 7 天趋势，P95 达 90% 或预测达 85% 提醒。仅在 requests_checked 和 n_minus_one_safe 经人工核实且均设为 true、峰值低于 30%、P95 低于 10% 时建议复核降配。它不会执行退机。

## 诊断与处置

可选 model 对象包含 url、name、token，分别填写兼容 Chat Completions 的 HTTPS 完整路径、模型名和令牌变量名。模型只接收规则、类别、观测摘要和本地技能片段。模型不可用时保留原始告警。HolmesGPT 通过原有桥接服务参与诊断。

七牛独立写入只支持已绑定探测地址的单个文件。配置独立写凭据、允许域名和源站地址。提交前检查源站 HTTP 200 且非空，仍需人工核实文件版本和内容。用量查询可参阅[七牛 CDN 文档](https://developer.qiniu.com/fusion/13365/fusion-api-usage-stats)。

既有桥接路径示例需将 bridge 和 allow 合入配置顶层。事件编号要与 Keep 的事件绑定，逐项匹配原审批信息。

```json
{
  "bridge":{"url":"https://bridge.example.invalid","token":"BRIDGE_TOKEN","enqueue_verified":false},
  "allow":{"case-id":{"account":"cloud-b","env":"prod","rule":"keep","route":"bridge","once_fen":0,"monthly_fen":0,"target":{"incident_id":"case-id","runbook_id":"reviewed-restart","namespace":"example","resource":"deployment","service":"sample"}}}
}
```

默认查询 /v1/approvals，仅关联唯一匹配的待审任务，保留原系统最终审批。核实原桥接服务能对该预案强制要求人工审批后才可开启 enqueue_verified。开启后若待审列表为空，可以提交 /v1/diagnosis，并禁止强制重新执行。此接口只交接事件，实际预案和最终执行仍由原系统控制。原系统已有自动化的资源必须先确认不会被重复操作。
