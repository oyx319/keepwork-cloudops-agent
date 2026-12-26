# KeepWork CloudOps Agent

面向腾讯云雄一、雄二、火山引擎和七牛云的协作式运营智能体。规则负责发现问题，AI 根据脱敏证据解释原因，人员通过钉钉按职责审批。故障恢复后，系统会生成可回放的技能和文档更新。

**本机管理后台**　独立的只读采集器和运营界面覆盖六大模块、按账号预算、风险复核、外部模型、钉钉本地回放与个人知识库交接。使用空数据卷启动时只运行本机探针。云凭据、外部模型和消息发送均未预置。

**生产告警**　[独立监听进程](docs/production-alerts.md)从 Alertmanager 和 Keep 读取生产告警，结合 Prometheus 复测与 HolmesGPT 归因建议，在指定钉钉群发送关联编号相同的分析报告和处理结果。首次接入静默建档，只通知新增告警。生产变更仍须审批。本机控制台不会启动该进程。

## 本机 Docker 体验

```sh
docker build -t keepwork-cloudops-agent:preview .
docker compose -f deploy/compose.pc.yaml up -d --wait
```

打开[运营总览](http://127.0.0.1:8080/#overview)。新安装和旧版首次升级都没有默认密码。在本机终端运行以下命令，使用 20 分钟内有效的一次性激活码，为 `admin` 设置自己的密码。初始化后前往[成员与权限](http://127.0.0.1:8080/#users)，点击“添加成员”或“分配权限”，分别勾选每个人可访问的云账号和功能模块。新成员默认未授权。详见[首次登录、分配权限与恢复](docs/console-access.md)。

```sh
docker compose -f deploy/compose.pc.yaml exec -T cloudops python -m pc.access setup
```

与已有后台并行体验时先设置环境变量 `CLOUDOPS_PORT=18080`，使用独立的 Compose 项目和数据卷。请阅读[本机配置与隐私边界](docs/pc-console.md)。

费用、余额与预算仅对获授“成本管理”的管理员和财务开放。部分账号授权只显示对应账单与账号预算。拥有全部账号的管理员或财务才可查看公司总预算并设置统一预警线。

只有管理员可以配置云服务、模型和钉钉凭据。在[云账号管理](http://127.0.0.1:8080/#accounts)选择“添加云服务”，为每个账号分别填写专用只读凭据。确认授权范围后点“验证并保存”。在账号的“管理”中可更换或移除本机凭据。请勿在源码、示例文件或 GitHub Actions 中填写云密钥。

云账号、外部模型和钉钉机器人配置使用 AES-256-GCM 加密。第一次启动会迁移旧版账号与模型文件。采集器和控制台各有独立密钥卷。**请分别备份密钥和数据，升级时保留原有项目名与卷。** 已有部署请先看[加密迁移和恢复手册](docs/credential-storage.md)。在“AI 与钉钉”填写机器人凭据不会开启真实订阅。

从[服务健康](http://127.0.0.1:8080/#health)核验账单和实例覆盖。在[AI 与钉钉](http://127.0.0.1:8080/#links)运行无密钥协议自检和权限矩阵。在[RSI 自我改进](http://127.0.0.1:8080/#rsi)查看回放、草案和个人知识库回执。GitHub Actions 的构建、下载、恢复和正式发布条件见[验证手册](docs/verification.md)。

## 五分钟验证

在仓库根目录使用 Python 3.12。以下为 Windows PowerShell 命令。Linux 使用 `.venv/bin/python`。

```powershell
py -3.12 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.lock
.venv/Scripts/python.exe -m cloudops demo
.venv/Scripts/python.exe -m pytest -q --cov=cloudops
```

演示会模拟同一脚本两次返回 HTTP 200 且正文为空。预期只产生一个事件，显示 `×2`。模拟审批与执行后，复测返回有效内容，事件恢复，最后出现 `rsi_review` 和三份草案文件名。临时目录在演示结束后自动清理。

| 模块 | 触发依据 | 典型结果 |
| --- | --- | --- |
| 服务健康 | HTTP、Keep、Prometheus、腾讯云实例 | 合并告警、AI 辅助诊断、恢复复测 |
| 成本管理 | 余额、当月消费、上期快照 | 低余额、阈值和月度变化提醒 |
| 资源生命周期 | 实例清单、导入的证书和域名 | 到期倒计时 |
| 安全管理 | 审计摘要和安全事件 | 异常登录、未审批提权、风险跟进 |
| 资源优化 | 14 天利用率、峰值、P95、冗余复核 | 7 天线性预测、降配复核建议 |
| RSI | 已恢复事件与正常、异常样本 | 复盘、技能、回放测试与审核 PR |

## 运行路径

```mermaid
flowchart LR
  A[云接口/监控/审计摘要] --> B[定时采集与规则]
  B --> C[(SQLite 事件与审计)]
  C --> D[只读 AI 诊断]
  D --> E[钉钉通知与审批]
  E --> F{角色与双层预算}
  F --> G[已有受控执行器]
  F --> H[独立白名单]
  G --> I[复测及结果核验]
  H --> I
  I --> J[RSI 回放与 PR]
  J --> K[审核发布与第二大脑交接]
```

- [平台接入与数据格式](docs/integrations.md) 列出各平台支持项、数据时效与缺口。
- [运维手册](docs/operations.md) 说明启动、钉钉指令、权限、预算、停用和回滚。
- [RSI、审核与第二大脑](docs/rsi.md) 说明模板、回放、发布和知识交接。
- [测试与交付记录](docs/verification.md) 区分本地验证和待联调项。

## 项目结构与扩展

- `cloudops/providers` 将真实服务响应转为统一观测，`agents` 计算规则并更新事件。
- `integrations` 包含钉钉 Stream、通知、模型和执行适配器。独立服务入口提供健康检查。`deploy/console` 提供限定本机使用的控制台与独立只读采集器。
- `policies` 校验账号和角色，`workflows` 以 SQLite 写事务预留预算并抢占执行权。
- `cloudops/rsi` 生成审阅材料，`skills` 保存随版本生效的操作手册，`tests/replays` 保存回放样本。

新增云厂商时在 providers 新增 read 实现并注册到 loader。独立服务通过变量名读取加密配置。在 tests 增加模拟响应、错误和单位换算用例。新增写操作必须先确定可执行对象、报价、复测、失败核对及回退方法，再注册专用处理器。禁止接入任意命令执行入口。
