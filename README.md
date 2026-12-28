# KeepWork CloudOps Agent

面向腾讯云双账号、火山引擎和七牛云的协作式运营智能体。规则识别风险，AI 根据受限证据提出待验证的原因。**告警可以自动跟踪，生产变更须走独立审批。**

## 架构总览

[![三条独立路径。只读采集结果进入运营后台，告警监听器向钉钉群推送分析与复测结果，单聊提出的变更申请通过审批后才能交给受控执行器。](docs/assets/architecture-overview.svg)](docs/architecture.md)

[架构详解](docs/architecture.md) · [放大部署与数据流图](docs/assets/architecture.svg) · [图解手册（PDF）](docs/architecture.pdf)

三条路径可以分别部署，状态和凭据分开保存。图中箭头表示数据或指令的流向，不代表某个环境的启用状态。

- **多云运营**　[PC 后台](docs/pc-console.md)和 [HTTPS 后台](docs/production-console.md)均通过 Unix 套接字访问只读采集器，按角色、账号与模块筛选数据。上图展示桌面版，服务端入口见[生产部署图](docs/production-console.md)。
- **生产告警**　[独立监听器](docs/production-alerts.md)读取 Alertmanager 和可选的 Keep 快照，首次静默建档。对新增告警结合 Prometheus 复测和可选的 HolmesGPT 初判，用同一编号向钉钉群发送分析与结果。群回复不能触发操作。
- **受控变更**　[独立服务](docs/operations.md)通过钉钉企业应用单聊核验身份。运维审批后按新增费用决定是否需要另一人加审。真实执行须显式启用，只能使用匹配的预案。本机复核不会授予执行权。

## 六大运营模块

| 模块 | 主要证据 | 典型结果 |
| --- | --- | --- |
| 服务健康 | HTTP、Keep、Prometheus、资源状态 | 归并告警、辅助诊断、恢复复测 |
| 成本管理 | 余额、最近六个完整月和当月账单 | 按月、产品和资源分析，核对公司与账号预算 |
| 资源生命周期 | 账单、续费清单、实例及导入资产 | 到期提醒、关联磁盘与快照复核 |
| 安全管理 | 已授权的审计摘要和安全事件 | 异常登录、未审批提权、覆盖缺口 |
| 资源优化 | 14 天利用率、峰值、P95、冗余核查 | 7 天趋势预测与降配复核建议 |
| RSI 自我改进 | 已核验案例、技能模板、正反样本 | 生成脱敏草案，回放后交由维护者审核 |

各模块依赖相应的数据源和权限。账单能证明发生过费用，资源是否仍在线还要查资源清单。探针恢复也只代表该目标通过复测。[查看完整证据要求与示例](docs/architecture.md#六大模块的证据要求)。

## 生产环境部署后台

使用[后台专用镜像](deploy/console.Dockerfile)部署 Web 和采集器。浏览器通过 HTTPS 访问网关，网关与源站使用双向 TLS。两个容器各有独立的数据卷和加密密钥。后台镜像不包含告警监听器，启用后台不会开启生产告警、钉钉订阅或变更执行。

以下命令使用[合成示例](deploy/console.example.json)离线生成 Kubernetes 清单和 Nginx 站点配置，方便审阅。示例域名和地址不能用于上线。每次指定一个新目录。

```sh
python deploy/console_manifest.py --config deploy/console.example.json --out local/console-example
```

证书准备、网络限制、首次管理员激活、验收及回退见[生产后台部署手册](docs/production-console.md)。真实配置和渲染结果请保存在受限目录。GitHub Actions 只对专用镜像做隔离验证，不会自动部署到集群。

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

## 文档导航

- [架构与数据流](docs/architecture.md) 说明运行边界、告警复测、预算审批、知识交接和源码入口。
- [生产后台](docs/production-console.md) 和 [PC 后台](docs/pc-console.md) 分别说明 HTTPS 部署和本机使用。
- [账号与模块授权](docs/console-access.md) 和 [凭据存储](docs/credential-storage.md) 说明权限及密钥如何隔离。
- [生产告警监听](docs/production-alerts.md) 说明消息去重、恢复判定、投递与停用。
- [平台接入与数据格式](docs/integrations.md) 列出各平台支持项、数据时效与缺口。
- [运维手册](docs/operations.md) 说明启动、钉钉指令、权限、预算、停用和回滚。
- [RSI、审核与第二大脑](docs/rsi.md) 说明模板、回放、发布和知识交接。
- [测试与交付记录](docs/verification.md) 区分本地验证和待联调项。

## 项目结构与扩展

- `cloudops/providers` 将真实服务响应转为统一观测，`agents` 计算规则并更新事件。
- `integrations` 包含钉钉 Stream、通知、模型和执行适配器。独立服务入口提供健康检查。`deploy/console` 提供桌面版与 HTTPS 版共用的控制台及独立只读采集器。
- `policies` 校验账号和角色，`workflows` 以 SQLite 写事务预留预算并抢占执行权。
- `cloudops/rsi` 生成审阅材料，`skills` 保存随版本生效的操作手册，`tests/replays` 保存回放样本。

新增云厂商时在 providers 新增 read 实现并注册到 loader。独立服务通过变量名读取加密配置。在 tests 增加模拟响应、错误和单位换算用例。新增写操作必须先确定可执行对象、报价、复测、失败核对及回退方法，再注册专用处理器。禁止接入任意命令执行入口。
