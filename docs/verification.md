# 本地与自动发布验证

## 从源码检查

使用 Python 3.12、Node 22 和支持 Linux AMD64 的 Docker。请在仓库根目录用空配置验证，不在 GitHub Runner 中配置任何云账号、AI 或钉钉密钥。

推送前使用 Gitleaks 8.30.1 在本机运行 `gitleaks git . --staged --redact=100` 检查暂存内容，再运行 `gitleaks git . --log-opts="--all --full-history" --redact=100` 检查已提交的历史。Actions 会校验工具包摘要并扫描检出的 Git 历史，发现匹配时停止构建。远端检查发生在推送后，如果真实密钥曾进入公开提交，请先在云平台吊销并轮换。

```sh
python -m pip install -r requirements.lock
python -m pip check
ruff check cloudops tests deploy
ruff format --check cloudops tests deploy
python -m pytest -q
node --test tests/console.mjs
python -m cloudops demo
docker compose -f deploy/compose.pc.yaml config --quiet
docker build -t keepwork-cloudops-agent:check .
python deploy/verify_image.py keepwork-cloudops-agent:check
```

Actions 另行构建并断网验证[生产告警镜像](production-alerts.md)。回放跨多个进程生命周期检查一次触发、一次恢复和同一事件编号。工作流不持有生产环境权限，也不向钉钉群发送消息。

检查脚本只启动临时后台和采集器。它们在不发布端口的 Docker 内部网络中使用临时文件系统，通过专用套接字卷通信。脚本使用临时账号验证首次激活、登录、退出、旧会话失效及三类凭据接口的管理员权限。另以单账号授权核对模块隔离、财务访问上限、公司预算隐藏和保存授权后旧会话失效。脚本同时验证采集端无身份、模型未启用、外部来源请求被拒绝、模拟回执与重复消息处理、技能回放和空账号状态。应用配置与健康检查的细节见[本机管理后台](pc-console.md)。

## HTTPS 后台镜像

Actions 单独构建 [HTTPS 后台镜像](../deploy/console.Dockerfile)，在禁网、只读根文件系统和临时数据卷内运行[登录与隔离检查](../deploy/verify_console.py)。检查镜像不含监听器、未启用后台事件任务、首次激活可用、受保护脚本要求登录、演练不可用、退出后会话失效。此项使用进程内测试客户端，真实域名、证书、网络策略与源站双向 TLS 需按[现场验收步骤](production-console.md#验收与回退)另行验证。

工作流不使用集群凭据，不应用生产清单，不把后台专用镜像混入桌面候选包。下列候选包恢复步骤只适用于原有交付物。

## 候选版本

当前工作流是 [CloudOps release](../.github/workflows/release.yml)，可在 [GitHub Actions](https://github.com/oyx319/keepwork-cloudops-agent/actions/workflows/release.yml) 查看。`deploy/verify.workflow.yml.example` 是同内容的恢复副本，测试会检查两者一致。

推送到 `main` 和 `ci/cloudops-validation`、向主分支发起拉取请求或手动检查都会构建临时候选包。构建任务运行 Python 测试、前端逻辑测试和隔离启动检查，上传镜像包、空配置、Compose、版本清单和校验文件，保留 5 天。第二个干净的 Runner 校验构建任务输出的清单摘要，恢复镜像，再运行隔离测试。随后使用虚拟版本号预演发布文件选择，预演不会创建标签或发布内容。

本机也可以使用同一套脚本。请从干净的提交构建，以便版本号对应实际源码。预览示例使用 PowerShell。

```powershell
$rev = git rev-parse HEAD
docker build --label "org.opencontainers.image.revision=$rev" -t "keepwork-cloudops-agent:$rev" .
.venv/Scripts/python.exe deploy/release_bundle.py bundle $rev "dist/$rev"
$hash = (Get-FileHash -LiteralPath "dist/$rev/SHA256SUMS" -Algorithm SHA256).Hash.ToLower()
.venv/Scripts/python.exe deploy/release_bundle.py restore $rev "dist/$rev" --manifest $hash
```

## 在 PC 上验证 GitHub 候选包

切换至已审核的目标提交，使用登录过的 GitHub CLI。下列 PowerShell 示例选择该提交在主分支上最近一次成功的推送。下载工具拒绝外部仓库、拉取请求、过期制品和其他提交。下载目录必须尚不存在。首次运行后可重复使用已核验的目录。

```powershell
$rev = git rev-parse HEAD
$run = gh run list --repo oyx319/keepwork-cloudops-agent --workflow release.yml --commit $rev --branch main --event push --status success --limit 1 --json databaseId --jq '.[0].databaseId'
if (-not $run) { throw "No successful push build" }
$dir = "dist/run-$run"
.venv/Scripts/python.exe deploy/fetch_candidate.py $run $rev $dir
if ($LASTEXITCODE) { throw "Candidate verification failed" }
$manifest = Read-Host "Enter the Manifest SHA256 from the verified build log"
.venv/Scripts/python.exe deploy/release_bundle.py restore $rev $dir --manifest $manifest
if ($LASTEXITCODE) { throw "Restore failed" }
```

下载工具比对 GitHub 制品摘要和体积，从对应构建日志读取 `manifest sha256`，再验证精确文件列表、每个文件摘要和源代码中的空配置。恢复会载入同名提交标签，若本机已有不同构建，请先保留原镜像标签。验证器同时支持以索引、清单或配置摘要标识镜像的 Docker 存储。它检查 OCI 内容、提交标签、平台和有序文件系统层，再用临时网络与空数据启动。任一环节失败应保留正在使用的版本。

隔离验证成功后设置 `CLOUDOPS_IMAGE=keepwork-cloudops-agent:<完整提交号>`，可用包内的 `compose.pc.yaml` 启动独立预览。已有本机开发环境应保留自己的 Compose 项目名和数据卷，核实绑定挂载是否覆盖镜像内的代码。工作流没有本机 Docker 的访问权限。

## 正式发布与回退

只有指定仓库推送符合 v主版本.次版本.修订号 的标签且提交属于 main 历史时，验证成功才可进入发布步骤。仅该步骤需要写发布权限。正式发布会上传 GitHub Release，不会改动用户电脑或生产云服务。公开仓库不应连接持有云权限的自托管执行器。应限制谁能推送发布标签。

本地升级前分别备份控制台、采集器数据卷和对应的密钥，核对前后版本的存储兼容性。保留前一版镜像标签与配置。加密迁移后只回退到能读取该格式的镜像，复查健康、数据时效和回放结果。不要在升级或回退时删除持久卷。详见[加密迁移和恢复](credential-storage.md)。
