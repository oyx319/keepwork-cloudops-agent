# 本地与自动发布验证

## 从源码检查

使用 Python 3.12、Node 和 Docker。请在仓库根目录用空配置验证，不在 GitHub Runner 中配置任何云账号、AI 或钉钉密钥。

```sh
python -m pip install -r requirements.lock
python -m pip check
ruff check cloudops tests deploy
ruff format --check cloudops tests deploy
python -m pytest -q
python -m cloudops demo
docker compose -f deploy/compose.pc.yaml config --quiet
docker build -t keepwork-cloudops-agent:check .
python deploy/verify_image.py keepwork-cloudops-agent:check
```

检查脚本只启动临时后台和采集器。它们在不发布端口的 Docker 内部网络中使用临时文件系统。脚本验证采集端无身份、模型未启用、外部来源请求被拒绝、模拟回执与重复消息处理、技能回放和空账号状态。应用配置与健康检查的细节见[本机管理后台](pc-console.md)。

## 候选版本

Actions 的工作流定义保存在 `deploy/verify.workflow.yml.example`。GitHub 只执行 `.github/workflows/release.yml`，有工作流写入权限的维护者可用模板安装。分支检测、拉取请求和手动检查都只产生临时候选包。构建任务上传镜像包、空配置、Compose、版本清单和校验文件。第二个干净的 Runner 校验任务输出的清单摘要，恢复同一镜像，再运行隔离测试。

本机也可以使用同一套脚本。请从干净的提交构建，以便版本号对应实际源码。预览示例使用 PowerShell。

```powershell
$rev = git rev-parse HEAD
docker build --label "org.opencontainers.image.revision=$rev" -t "keepwork-cloudops-agent:$rev" .
.venv/Scripts/python.exe deploy/release_bundle.py bundle $rev "dist/$rev"
$hash = (Get-FileHash -LiteralPath "dist/$rev/SHA256SUMS" -Algorithm SHA256).Hash.ToLower()
.venv/Scripts/python.exe deploy/release_bundle.py restore $rev "dist/$rev" --manifest $hash
```

验证远端下载的包时，应从可信构建记录获取清单摘要。不要只信任同一下载包内的摘要。验证完成后，设置 `CLOUDOPS_IMAGE=keepwork-cloudops-agent:<完整提交号>`，用发布包内的 compose.pc.yaml 启动隔离预览。

## 正式发布与回退

只有指定仓库推送符合 v主版本.次版本.修订号 的标签且提交属于 main 历史时，验证成功才可进入发布步骤。仅该步骤需要写发布权限。正式发布会上传 GitHub Release，不会改动用户电脑或生产云服务。公开仓库不应连接持有云权限的自托管执行器。应限制谁能推送发布标签。

本地升级前备份控制台和采集器数据卷，核对前后版本的存储兼容性。保留前一版镜像标签与配置。回退时切回前版镜像并复查健康、数据时效和回放结果。不要在升级或回退时删除持久卷。
