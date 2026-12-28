# 运营管理后台的 HTTPS 部署

[返回首页](../README.md) · [架构与权限](architecture.md) · [成员管理](console-access.md) · [密钥与恢复](credential-storage.md)

这份手册只部署运营后台和只读采集器。它们共用一个 Pod，分别保存数据和主密钥。部署后台无需创建告警监听器、修改告警路由或开通钉钉订阅。本文所有地址都是文档示例，不代表任何在线环境。

```mermaid
flowchart LR
    U["浏览器"] -->|HTTPS| G["Nginx 网关"]
    G -->|双向 TLS| S["仅允许网关来源的 NodePort"]
    S --> W["后台 web"]
    W <-->|Unix 套接字| C["采集器 collector"]
    W --- D["用户、会话和复核卷"]
    C --- V["凭据密文、账单和快照卷"]
    C -->|已授权的只读查询| P["云平台 API"]
```

## 选择运行方式

| 项目 | 本机体验 | HTTPS 后台 |
| --- | --- | --- |
| 构建入口 | [默认 Dockerfile](../Dockerfile) 和 [PC Compose](../deploy/compose.pc.yaml) | [后台专用 Dockerfile](../deploy/console.Dockerfile) 和 [清单生成器](../deploy/console_manifest.py) |
| 入口 | 回环 HTTP，仅限本机 | 一个精确域名，浏览器验证网关证书，网关与源站相互验证 |
| 采样 | 本机探针和故障演练 | 关闭本机演练、事件轮询、真实变更、Stream 和自动提交。配置云身份后只读采集器仍会独立运行 |
| 初始状态 | 使用本机数据卷 | 新卷没有成员密码、云身份、模型密钥或机器人凭据。不会继承桌面数据 |

服务端镜像不包含 `cloudops.alerts`。[运行配置](../deploy/console.server.json) 和 [后台启动检查](../deploy/console/web.py) 共同限制后台任务。无需部署其他服务来获得管理页面。关闭后台也不会改变单独部署的监听器。

## 1. 准备私有配置和镜像

以下命令使用仓库根目录下的 POSIX Shell、Python 3.12 和 Docker BuildKit。先复制[公开示例](../deploy/console.example.json)，只在受限环境填写站点参数。配置文件和输出都放在 Git 忽略的 `local/` 目录。不要把口令、证书内容、Webhook、集群配置或员工信息写进配置。

```sh
umask 077
mkdir -p local
test -e local/console.local.json || cp deploy/console.example.json local/console.local.json
```

| 字段 | 要求 |
| --- | --- |
| `host` | 小写完整域名，不含协议、端口、路径或通配符。浏览器域名、网关的 SNI、源站证书 SAN 和应用的 Host 必须一致 |
| `namespace` | 后台专属命名空间。首次上线前由平台管理员创建，不复用系统或告警命名空间 |
| `image` | 专用镜像的版本标签或可在节点上解析的摘要，禁止使用 latest。节点预置的引用必须完全一致 |
| `gateway` | 集群实际看见的网关来源 IPv4。若经过 NAT，先确认转换后的来源 |
| `node`、`node_port` | 运行该 Pod 的节点内网 IPv4 和未占用的 NodePort。模板限制在 30000 至 32767 |
| `dns` | 容器实际使用的 DNS IPv4，需按现场的节点 DNS 或集群解析路径核实 |
| `storage_class` | 支持 ReadWriteOnce 的可用存储类。示例申请 1 GiB 后台卷和 4 GiB 采集卷，部署前核对容量与费用 |

先把 `image` 改为本次构建使用的完整标签，再执行构建。离线构建可预载已核实的 Python 基础镜像并提供与目标平台、[依赖锁](../requirements.lock) 匹配的完整 wheel 目录。

```sh
CFG=local/console.local.json
IMAGE=$(python -c 'import json,sys;print(json.load(open(sys.argv[1]))["image"])' "$CFG")
docker buildx build --load --platform linux/amd64 -f deploy/console.Dockerfile -t "$IMAGE" .
```

离线方式在上述构建命令中增加 `--network=none --build-context wheelhouse=./local/wheels --build-arg PYTHON_IMAGE=已预载的基础镜像引用`。在受控通道核对镜像摘要后，将镜像预置到可调度节点。清单采用 `imagePullPolicy: Never`，不会从外网自动拉取。单节点和本地卷不能提供跨节点故障转移。

## 2. 准备密钥与证书

密钥由受信任的部署系统在目标命名空间单独创建。生成器不输出 Secret。首次配置时分别生成两个独立的 32 字节随机二进制主密钥。升级或恢复时复用原密钥及配对卷。

| 位置 | 需要的内容 | 读取边界 |
| --- | --- | --- |
| `web-key` | `master` | 仅后台，保护模型与机器人凭据 |
| `collector-key` | `master` | 仅采集器，保护云身份 |
| `origin-tls` | `server.crt`、`server.key`、`ca.crt` | 仅后台。源站证书含服务域名，信任链用于校验网关客户端 |
| 网关 TLS 目录 | `fullchain.pem`、`edge.key` | 受信任的公网证书链与对应私钥 |
| 网关 TLS 目录 | `client.crt`、`client.key`、`ca.crt` | 专用客户端身份及验证源站的 CA 信任链 |

模板使用 `/etc/nginx/console-tls/`。根据受控证书挂载修改渲染后的路径。内部 CA 的签发私钥不得安装在应用或网关上。网关和源站分别使用客户端认证、服务端认证用途的证书。记录到期日并安排轮换。更换 CA 时先让双方信任新旧链，再逐端替换证书，验证后移除旧信任。密钥通过 `subPath` 挂载，更新 Secret 后需按计划重建 Pod。替换数据加密主密钥前须单独迁移密文。

## 3. 生成清单并核对隔离范围

```sh
NS=$(python -c 'import json,sys;print(json.load(open(sys.argv[1]))["namespace"])' "$CFG")
OUT=local/console-review
python deploy/console_manifest.py --config "$CFG" --out "$OUT"
kubectl config current-context
kubectl -n "$NS" get namespace "$NS"
kubectl -n "$NS" get secret web-key collector-key origin-tls -o name
kubectl -n "$NS" apply --dry-run=server -f "$OUT/resources.json"
```

每次选择新的输出目录，避免覆盖上一次审核结果。生成器只写 `resources.json` 和 `console.conf`。审核生成的两份文件，确认命名空间、目标节点、域名、存储类、镜像和入口均正确。

- 清单只包含一条 NetworkPolicy、两个 PVC、单副本 Deployment 和一个 Service。更新采用 Recreate，会有短暂停机。容器以非 root 身份运行，根文件系统只读，禁用服务账号令牌挂载。
- 仅后台监听 TLS。采集器只监听共享 Unix 套接字，后台以只读方式挂载套接字目录。两个容器不互相挂载对方的业务卷或凭据密钥。
- 策略按后台标签选择 Pod，允许网关访问 8443，出站允许指定 DNS 和排除保留内网段后的 IPv4 HTTPS。它没有按厂商域名细分出口。按现场要求增加出口控制。核实 CNI 实施策略，检查是否存在其他叠加放行规则，并在节点防火墙或安全组限制 NodePort 来源。不要向公网放行源站端口。
- `externalTrafficPolicy: Local` 要求网关指向有就绪副本的节点。多节点环境需先约束调度与卷位置，或配置能跟随就绪节点更新的内网入口。

完成环境审核后再执行下列操作。

```sh
kubectl -n "$NS" apply -f "$OUT/resources.json"
kubectl -n "$NS" rollout status deployment/console --timeout=180s
kubectl -n "$NS" get pod,pvc,service
```

## 4. 启用网关和首次登录

1. 从网关侧使用客户端证书、私钥和受信任 CA 测试源站。请求使用配置的域名作为 SNI，Host 不附端口。`/healthz` 应返回 `status=ok` 和 `monitoring=false`。移除客户端证书后必须握手失败。TCP 就绪探针不能代替这一检查。
2. 保留已有站点配置。在 Nginx 的 `http` 上下文中单独引入生成的 [站点配置](../deploy/console.nginx.conf.template)，校对证书文件、监听选项、TLS 版本及域名冲突。执行 `nginx -t`，成功后平滑重载。将域名指向网关，复查原有站点。
3. 通过浏览器验证 HTTP 页面跳转至 HTTPS，证书链与域名正确。登录页面只提供首次激活提示。由授权运维人员在受信任终端执行以下命令，不要在 CI、录屏或工单中执行。

```sh
kubectl -n "$NS" exec deployment/console -c web -- python -m pc.access setup
```

4. 使用 `admin`、一次性激活码和自己设置的 15 至 128 个字符密码登录。激活码 20 分钟有效，首次激活前可重发并作废旧码。初始化完成后，该命令无法覆盖管理员密码。按[角色、账号及模块](console-access.md)分配权限。只在后台配置经过云平台核实的只读身份。
5. 验证非管理员不能修改凭据。使用无痕窗口确认未授权访问受保护接口被拒绝。会话 Cookie 使用 `__Host-` 前缀、Secure、HttpOnly、SameSite=Strict。伪造转发头不能代替 TLS，跨站写入应被拒绝。

## 验收与回退

| 验收项 | 预期结果 |
| --- | --- |
| 服务端 | 两个容器就绪，两个卷均为 Bound，重启次数稳定，采集器套接字可用 |
| 网关 | 登录页及登录脚本可访问。外部健康检查路径被屏蔽。无会话请求 `/ui/app.js` 返回 401 |
| 权限 | 匿名请求带 `X-CloudOps: local` 访问 `/console/accounts`、`/auth/users` 或 `/console/costs` 返回 401。跨站登录返回 403 |
| 功能边界 | 后台不提供桌面演练，未配置身份时没有实际采集。独立告警服务副本数和原通知路由保持不变 |

更新前记录镜像引用、网关配置和清单，分别备份业务卷及其密钥。若新站点验证失败，先撤回新增网关配置，检查语法并平滑重载。首次安装可将本命名空间的 `deployment/console` 缩至零。升级回退前确认数据库与旧镜像兼容，恢复匹配的清单和镜像。保留 PVC 和 Secret，不删除命名空间，不操作告警工作负载。备份、跨机恢复与证书续期需由运行环境另行安排。

[验证流程](verification.md) 在断网临时容器中核验后台镜像。推送代码不会向生产集群应用清单。公开提交只包含模板与合成示例，禁止附带渲染结果、私有构建包、运维连接脚本、真实网址、账号别名、证书、登录截图或激活码。
