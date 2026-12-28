# 凭据加密、迁移和恢复

## 数据和密钥在哪里

| 服务 | 业务数据卷内的文件 | 独立密钥卷 | 读取者 |
| --- | --- | --- | --- |
| PC 采集器 | `identities/<账号标识>.json` | `collector-keys` | collector |
| PC 控制台 | `private/models.json`、`private/dingtalk.json` | `console-keys` | cloudops |
| HTTPS 采集器 | 独立采集卷内的 `identities/` | `collector-key` Secret | collector |
| HTTPS 后台 | 独立后台卷内的 `private/` | `web-key` Secret | web |
| 独立智能体 | `agent-private/variables.json` | `agent-keys` | 单独运行的 worker |

表中的 `<账号标识>` 指采集器使用的内部标识。迁移时保留原文件名，避免影响解密。

默认 Compose 为卷名加项目名前缀。服务内的数据根目录是 `/app/runtime`，主密钥文件为 `/app/vault-keys/<角色>.key`。服务角色分别为 `collector`、`console` 和 `agent`。每个服务使用独立的 32 字节随机主密钥。新部署要把密钥卷纳入单独的受保护备份。不要把密钥值放入 Dockerfile、Compose、命令参数、日志或 GitHub。

整个凭据文件使用 [cryptography 的 AESGCM](https://cryptography.io/en/latest/hazmat/primitives/aead/) 加密。每次写入产生新的 12 字节随机 nonce，认证数据绑定版本、服务角色和文件名。替换前会检查密文能否还原，写入同目录的私有临时文件，再原子替换并同步目录。文件权限为 0600。项目中的示例、构建镜像和 GitHub Actions 不需要真实凭据。

**保护范围**包括静态文件中的访问标识、密钥和对应配置。账单、资源、预算、角色表、账号采集偏好、操作记录和 SQLite 数据库仍按原方式保存。请保护这些业务数据。服务运行时仍需解密，控制容器或宿主机的人员可以接触这些数据。PC 版仅适用于受信任的本机回环网络。HTTPS 版通过 `CLOUDOPS_KEY_FILE` 指定单独挂载的二进制密钥文件，部署前请核对[服务端存储与证书](production-console.md#2-准备密钥与证书)。历史备份、磁盘空闲块、容器旧环境变量和用户另存的源文件不会自动擦除。

## 现有 PC 升级

1. 核实原项目名和数据卷，确认使用可信构建。保留原来的 `collector-data` 和 `runtime`。停止配置编辑，先备份数据，再升级两个服务。不要执行 `down -v` 或清理密钥卷。
2. 未预置密钥时，首次启动会在各自独立的密钥卷中生成主密钥。旧版账号和模型 JSON 会先检查结构，再就地加密。配置版本、验证状态、已启用模型、账号地域、暂停状态和账单关联均沿用。空数据卷不预置账号。各服务应各自只有一个写入进程。
3. 如果升级中断，保留同一个密钥卷重新启动。首次转换完成后，目录中有经过认证的 `.initialized.vault` 标记。后续遇到明文替换、错误密钥或损坏的密文会拒绝读写。不要删除标记或尝试生成新密钥覆盖旧卷。检查容器的卷名以及原始密钥备份。
4. 在“云账号管理 → 管理”核对“凭据保护”。在“AI 与钉钉”核对模型配置和机器人状态。配置机器人不会开启真实发送。以下命令只汇报校验的文件数，请把 Compose 路径和项目名换成实际部署使用的值。

```sh
docker compose -f deploy/compose.pc.yaml exec -T collector python -m pc.safekeep collector check
docker compose -f deploy/compose.pc.yaml exec -T cloudops python -m pc.safekeep console check
```

旧的 PC Stream 订阅在 `console_stream`、`stream_replies` 已启用且企业与角色映射验证通过后，若从未保存过凭据，会兼容读取进程中原有的 `DING_CLIENT_ID`、`DING_CLIENT_SECRET` 和可选 `DING_ROBOT_CODE` 并加密保存。确认迁移后，删除部署环境中的旧变量并重建容器。本地回放不读取这些变量。主动移除凭据后会保留加密的移除标记，避免从残留环境变量重新接入。PC 使用单聊会话回复，Robot Code 留作配置，不会主动发群消息。

## 先做离线快照的升级方式

以下以采集器为例。先停用写入进程，使用已有数据卷名、单独的密钥卷和新的快照卷。示例假定已加载经过核验的镜像，`IMAGE`、`DATA`、`KEYS`、`BACKUP` 已设置为相应的镜像标签与卷名。先用 `docker volume inspect` 核对原数据卷，写错卷名可能创建空卷。

```sh
docker run --rm --network none --read-only --cap-drop ALL \
  -v "$DATA:/app/runtime:ro" -v "$KEYS:/app/vault-keys" -v "$BACKUP:/recovery" \
  "$IMAGE" python -m pc.safekeep collector prepare

docker run --rm --network none --read-only --cap-drop ALL \
  -v "$DATA:/app/runtime" -v "$KEYS:/app/vault-keys:ro" -v "$BACKUP:/recovery:ro" \
  "$IMAGE" python -m pc.safekeep collector compare
```

- `prepare` 以只读方式加载业务数据，校验旧配置，生成并回读验证加密快照 `/recovery/collector.vault`。已有同名快照时拒绝覆盖。快照只包含凭据文档。业务数据库、历史与偏好需要另行备份。
- `compare` 用原密钥核对当前文档与快照，完全相符才迁移，之后重新解密检查。已加密的数据也可以用只读挂载执行同一核对。发生变动时先查清原因。
- 要演练恢复，使用新的空数据卷替换第二条命令的 `DATA`，操作改为 `recover`，随后执行 `compare`。该命令只往空凭据目录写密文，拒绝覆盖已有数据。应先在隔离环境恢复，并同时核对对应时期的业务数据。旧版明文程序不能读取新版密文。
- 控制台使用同样操作，把服务角色改为 `console` 并换成控制台自己的数据和密钥卷。快照名称为 `console.vault`。两个角色的快照和密钥不可混用。

## Windows 密钥保护选项

在 Windows PowerShell 7.2 及以上版本下，首次迁移前可用 `deploy/provision_key.ps1` 为**全新**密钥卷预置主密钥。脚本使用当前用户的 [Windows DPAPI](https://learn.microsoft.com/en-us/dotnet/api/system.security.cryptography.protecteddata) 保护恢复文件。它不会导出或重置已有的主密钥。恢复文件应保存在仓库外受限的本机目录。该保护依赖原 Windows 用户和机器环境，不能替代跨机器灾备。

```powershell
$params = @{
    Service = 'collector'
    Volume = 'example-pc_collector-keys'
    Image = 'keepwork-cloudops-agent:preview'
    RecoveryFile = Join-Path $env:LOCALAPPDATA 'cloudops-collector.dpapi'
}
./deploy/provision_key.ps1 @params -Operation New
./deploy/provision_key.ps1 @params -Operation Verify
```

使用可信本机镜像。另为控制台设置 `Service = 'console'`、独立卷名与另一个恢复文件。将已预置的卷声明为 Compose 外部卷，只读挂载到各自的 `/app/vault-keys`。恢复时提供原角色和恢复文件，指定一个未使用过的新卷名并用 `-Operation Restore`，验证后再绑定到恢复环境。也可以用 [Compose secrets](https://docs.docker.com/compose/how-tos/use-secrets/) 注入只读的 32 字节二进制文件，设置 `CLOUDOPS_KEY_FILE` 为文件路径。显式指定的文件缺失或格式错误时不会生成替代密钥。

## 独立服务的旧环境变量

`deploy/compose.yaml` 用于非 PC 的独立智能体。其配置继续填写变量名。新版 Compose 不再给常驻容器挂载 `secrets.env`。有存量值时，在首次启动前从标准输入导入，只在此独立服务的卷中保存密文。请确认项目名和卷名，先停止旧服务的写入，保留受控的恢复手段。

```powershell
docker compose -f deploy/compose.yaml build
Get-Content -Raw -Encoding utf8 local/secrets.env | docker compose -f deploy/compose.yaml run --rm --no-deps -T cloudops python -m cloudops.agent_secrets
```

支持单行 `NAME=value`、单引号包裹的字面值，或以变量名为键的 JSON 字符串映射。复杂值请用 JSON，不执行 shell 展开。导入前验证整组值，存在旧配置时必须明确使用 `--replace` 才会整组替换。确认文件数量、服务状态和访问结果后，再安全处置旧明文源文件并重建常驻服务。没有旧值时跳过导入。配置加密变量目录后，已移除的密钥不会回退到进程环境。未配置该目录的独立进程仍支持由外部密钥管理系统注入变量。
