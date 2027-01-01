# 重跑实验

使用临时目录和专用环境。不要在已配置的工作台目录、生产卷或有用户 .env 的目录执行。所有含账号字段的测试均使用生成的无效域名或只允许回环连接的夹具。不要通过授权真实邮箱来试验。

## Linux 与 macOS

从仓库根目录开始。验收驱动依赖 psutil，浏览器部分另需 Playwright、本机 Chromium、测试用 Firefox/WebKit 和对应 Linux 系统库。回归测试额外需要 httpx、Node 和 OpenSSL。性能驱动与被测应用用独立 Python 路径。请将 CHROMIUM 指向已安装的测试浏览器。

```sh
set -eu
lab=$(mktemp -d)
git worktree add --detach "$lab/v605" 7ee8335d441471082b84f20d5f0012a0086e53cf
for v in base rc driver; do python3.12 -m venv "$lab/$v"; done
base="$lab/base/bin/python"
rc="$lab/rc/bin/python"
driver="$lab/driver/bin/python"
"$base" -m pip install -r "$lab/v605/requirements.txt"
"$rc" -m pip install -r requirements-py312.lock
"$driver" -m pip install psutil playwright
"$driver" benchmarks/measure.py "$lab/v605" --python "$base" --browser "$CHROMIUM" > "$lab/linux-605.json"
"$driver" benchmarks/measure.py . --python "$rc" --browser "$CHROMIUM" > "$lab/linux-610.json"
"$driver" benchmarks/measure.py . --python "$rc" --eager > "$lab/linux-eager.json"
"$driver" benchmarks/floors.py "$rc"
"$driver" benchmarks/upgrade.py "$lab/v605" "$base" "$rc"
"$driver" benchmarks/idle_pair.py "$rc"
WB_WIRE=1 "$driver" benchmarks/mail_flow.py "$rc" "$CHROMIUM"
"$driver" benchmarks/large_inbox.py "$rc" "$CHROMIUM"
"$driver" benchmarks/bridge_contract.py
"$driver" benchmarks/inventory.py
"$driver" benchmarks/summarize.py
"$rc" -m pip install httpx playwright
mkdir "$lab/home"
HOME="$lab/home" WORKBENCH_DATA_DIR="$lab/home/data" DRY_RUN_EMAIL=true "$rc" -m unittest discover -s scripts -p 'test_*.py' -v
```

summarize.py 默认读取项目内 results 的受控结果。重跑后可在独立检出目录替换同名文件。Firefox 或 WebKit 测试用 WB_BROWSER=firefox 或 WB_BROWSER=webkit 执行 mail_flow.py。首次安装浏览器可能需要额外下载。Mac 不应以零值代替不支持的 PSS 和 /proc 统计，使用系统工具另记物理占用和唤醒。测试使用 openssl 生成只在临时目录有效的自签 TLS 证书，不写系统信任。

## Linux Docker

两版使用相同基础镜像摘要。基线原本没有此 Docker 入口，基线 Dockerfile 只封装旧代码，保留旧依赖。基准驱动和 psutil 只读挂载，服务指标为容器内应用子进程，未计 Docker 守护进程、镜像解压和容器启动时间。部署另用 docker compose 验证项目配置及真实默认 CMD。

```sh
docker build -f benchmarks/docker-baseline.Dockerfile -t wb:605 "$lab/v605"
docker build -t wb:rc .
mkdir -p "$lab/meter"
cp benchmarks/measure.py "$lab/meter/"
docker run --rm --user "$(id -u):$(id -g)" -v "$lab/meter:/driver" wb:rc python -m pip install --no-cache-dir --target /driver psutil
chmod -R a+rX "$lab/meter"
for tag in 605 rc; do
  docker run --rm --network none -v "$lab/meter:/driver:ro" "wb:$tag" python /driver/measure.py /opt/workbench
done
docker compose -p workbench610rc config -q
```

本次云端镜像构建的 pip 下载步骤用 BuildKit secret 挂载云端 CA，未将其复制到镜像，未禁用证书检查。Mutt 比较使用同一基础镜像和 Debian bookworm 的 mutt 包，镜像名 wb:mutt。以 `docker run --user 65534:65534 --network none --rm -i wb:mutt python - < benchmarks/compare_mutt.py` 执行。基准没有包含真实邮件附件、生产网络和真实租户延迟。

## Mac 验收边界

先核对主机、架构、系统、Python 及 Hermes 版本。仅检查项目清单或 Git 版本，不读取凭据。先跑隔离测试和基准再执行 [本地安装](../CANDIDATE.md)。核对默认启动、退出、重复启动、MCP 初始化、插件版本、VoiceOver 和 Safari。不要改登录项、系统安全设置、现有账户或其他服务。未通过门槛时保留候选状态，真实账户授权和投递须单独确定。
