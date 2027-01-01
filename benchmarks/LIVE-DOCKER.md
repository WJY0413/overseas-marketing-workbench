# Workbench 6.1.0 RC3c · Linux amd64 Docker 补证

**保留候选。容器构建、同机回载、启动、合成收件原页显示及模拟发送通过最小回归。整个版本尚未通过验收。** 只在 `codex/6.1.0-coldpath` 追加证据。应用、审批、恢复和配置都保持不变。[原生自动显示](LIVE.md)与[历史 Docker 对照](PLAN.md)各自保留。

## 身份与安装

- 源码为 [7000a15e161f81d97206bcac4ead3bba32348328](https://github.com/WJY0413/overseas-marketing-workbench/tree/7000a15e161f81d97206bcac4ead3bba32348328)，上轮证据为 `cd479ec7317f4f987f8b62ec68f90365a33af9d3`。构建目录 `/workspace/next/live/candidate`。Git 归档、既有本地 ZIP 和目录内的 336 个跟踪文件逐个核对，包括 335 条校验记录对应的文件及清单本身。
- 本机 `/workspace/Workbench-6.1.0-live-7000a15.zip` 的 SHA256 为 `3dd80512852d9cae304410e35dc7c23256981436c9af16cc27d9275278999a72`。[GitHub ZIP](https://github.com/WJY0413/overseas-marketing-workbench/archive/7000a15e161f81d97206bcac4ead3bba32348328.zip) 既有副本的 SHA256 为 `9e800e03b081395949a4257fc323a5544e4fb7f98834c3948d89e6c1be347cce`。两种打包格式的字节不同。
- 新镜像 `wb:live-7000a15`，`linux/amd64`，ID `sha256:dad07910e6d10b55a95b481ffefabf38db8b8a5fe9916faea648758f76551b8d`，逻辑大小 212,531,231 字节。`/workspace/Workbench-6.1.0-live-7000a15-linux-amd64.tar` 为 221,163,520 字节，SHA256 为 `2e2fb29140ab2a31775f8f1910db156d4434af81863f20a2d4028e1b7a3f87af`。制品仅保留在云工作区。
- 对照 `wb:plan` 固定在 `35eefd4921588d851afee4e2290b3b48622b203c`，ID `sha256:2b8574faa4cb6cc83d115b16afd8ae86dd2af6da3c00b077b43c03630763693b`。`/workspace/Workbench-6.1.0-plan-35eefd4-linux-amd64.tar` SHA256 为 `a204eeafb0b6ce40af0412a27433501e9687468885fd4d1c1b0a2c7389401d5e`。复用已装的同 ID 镜像，原 tar 未覆盖。
- [构建](results/live-docker/build.txt)沿用 RC3b 已有的 `/workspace/night/buildfile`。与固定 Dockerfile 的唯一差异是 pip 步骤的临时公共 CA 挂载和 `PIP_CERT`。依赖步骤命中缓存，两版前 7 层一致，未安装新依赖。未验证在空缓存主机上直用原 Dockerfile 联网重建。[预检](results/live-docker/preflight.txt) · [来源核对](results/live-docker/audit.txt) · [镜像身份](results/live-docker/identity.json) · [11 层和 87 个文件离线核验](results/live-docker/verify.txt) · [对照核验](results/live-docker/baseline-verify.txt)。
- [默认入口及模拟发送](results/live-docker/smoke.txt)使用本轮构建的镜像。另将 tar [回载到同一守护进程](results/live-docker/load.txt)，核对同一 ID 并在新容器确认版本、用户和默认演练模式。已有层可复用，未做全新宿主安装。启动和功能用例没有为回载再跑一次。
- 运行均为 `--network none`、只读根目录、空临时配置、丢弃 capability、禁止提权。默认入口为 UID/GID 10001 的 `python -m app.server`，`/health` 返回 6.1.0。模板缓存可读，pip check 正常，保留只读缓存提示。空配置访问收件箱、通讯录、CRM、发送记录后未启用核心。首开模板触发初始化。下面的计时用已初始化的数据库。
- [4 项队列测试](docker_live_smoke.sh)使用同一源码的 `scripts/test_queue_safety.py`，容器从自身镜像导入应用。临时 SQLite、FakeSMTP、禁止连接和外部进程。检查冻结队列仅提交一次、附件字节、结果未知不自动重试、演练不调用传输。无真实邮箱、外发、业务数据或客户库。没有重跑线级丢包测试。

## 同机服务采样

[原始 12 轮数据及元数据](results/live-docker/catalog.jsonl) · [实际顺序](results/live-docker/bench.txt) · [复算与配对差值](results/live-docker/summary.json)。数据 SHA256 为 `bf402b877a9c5ea4020b5b24e9611b10ccf7233842e5e03a0295beadc378a201`。

Debian 13，Linux 6.18.64 x86_64，Xeon Platinum 8573C，可见 5 CPU，配额 4 核、16 GiB，Docker 29.9.2，容器 Python 3.12.16，驱动 Python 3.12.14，psutil 7.2.2。只取 [PLAN 的常规顺序](catalog_bench.py)，剔除原三版顺序中的第一位，第二、三位映射到 B、C。依次 BC、CB、BC、CB、CB、BC。每轮在运行中的容器里创建新服务进程和新目录，不清系统文件缓存，无业务预热。无并行浏览器、构建或人为争用。

沿用 RC2 生成器，一次生成 1,000 家公司、1,000 位联系人、100 份各 8 KiB 的草稿、一个假发件账户。两版与浏览器共用逐字节相同的 1,978,368 字节快照，SHA256 为 `6a7d93c05f8a188b4db40159abb2b5ad76a7d398f07076fc0364e7dbe613dc38`。历史组的生成时间戳不同。服务组关闭同步，测试钩子拒绝应用主动连接。每轮验证已安排 100、排除 900、可新增 0、队列为空、100 草稿及零活动记录。

下表为 P50 / P95，单位 ms。每版首访 n=6，最近秩第 3 和第 6 个值，P95 即最大值。每页暖读 3 次，合并 n=18。首次动作合计按轮求和后再算分位数，排除中间暖读、断言、采样及静置。启动为创建进程至首次健康检查成功。HTTP 计时包括容器内回环请求到读完响应体，不含浏览器。

|动作|RC3b 历史|RC3b 同期 B|RC3c 同期 C|
|---|---:|---:|---:|
|启动至就绪|389.685 / 469.342|428.030 / 553.175|356.244 / 603.355|
|CRM 首访 HTTP|12.169 / 17.989|13.362 / 29.671|11.578 / 16.723|
|CRM 暖读 HTTP|10.722 / 13.815|12.284 / 28.768|11.085 / 23.643|
|八页首读|84.393 / 202.970|104.981 / 145.391|83.077 / 115.412|
|首次只读计划|829.739 / 1140.173|1172.768 / 1733.805|827.180 / 1041.049|
|八页加计划|932.192 / 1236.735|1269.596 / 1879.196|910.257 / 1156.461|
|首次队列状态|408.416 / 515.387|482.168 / 586.835|397.465 / 445.287|
|八页加计划和队列状态|1351.624 / 1752.122|1770.380 / 2327.395|1282.773 / 1569.079|
|再计启动|1561.656 / 2141.807|2066.873 / 2880.570|1720.870 / 1958.899|

八页依次为首页、收件箱、通讯录、Dealer CRM、发送记录、模板、设置、计划器。随后各页暖读，POST `/api/planner/run` 的 Dealer 限量为 50。八页和只读计划后核心均未启动，首次 GET `/queue/handoff/status` 激活完整核心并返回 idle。完整路径截至状态检查，不包含发送或所有可选依赖。

两版 CRM 首访均低于 [100 ms 参考线](COLD.md)。六对里 C 的 CRM 首访只有三对更快，启动就绪 P95 慢 50.180 ms。含队列累计六对均缩短，差异主要出现在计划和交接阶段。RC3c 的应用改动集中在收件显示，未改这些业务逻辑。共享主机、短样本和历史 B 值波动限制了归因。保留原 B 相对同期 RC2 的 1752.122 对约 1628.8 ms 回退。完整路径无新增硬门槛，万封争用的 1500 ms 限值另计。

|仅服务进程，P50 RSS / PSS，MiB|RC3b 历史|B|C|
|---|---:|---:|---:|
|就绪|34.465 / 28.166|34.461 / 28.223|34.465 / 28.252|
|八页后|36.164 / 29.865|36.133 / 29.918|36.223 / 29.998|
|只读计划后|69.941 / 63.637|69.938 / 63.697|70.016 / 63.732|
|队列状态后|77.164 / 70.926|77.297 / 71.043|77.312 / 71.064|

完整激活后 B、C 的 P95 RSS / PSS 为 77.379 / 71.084 和 77.484 / 71.154 MiB。没有预设全载内存门槛，不判通过。仅首对在完整激活后各观察 12 秒，CPU 增量为 10 / 0 ms，读写字节增量均为 0。短窗口存在计数分辨率限制。未计浏览器、测试驱动、Docker 守护进程或虚拟机。

## 原页收件和浏览器单次检查

[4 个浏览器原始样本](results/live-docker/page.jsonl)的 SHA256 为 `88fc3f16927dacd34adf2775e43cff75a37262830c5a03e775a97c46857040cb`。[测试程序](docker_live_page.py)复用 [合成 IMAP 和受限连接](mail_flow.py)、[原页观察器](live_receive.py)、[可见性判据](receive50.py)和 [CRM 展开检查](trace_cold.py)。Playwright 1.62.0，1280 × 800，Linux 无头浏览器位于容器外，未使用用户浏览器。沿用现有引擎环境及其[宿主依赖检测提示](results/live-docker/engines.txt)。

每个组合新开容器和浏览器。先等服务健康并让一个合成账号进入空箱 IDLE。未发布端口。测试驱动将页面同源 GET 通过 Docker 标准输入输出转给容器回环 HTTP，返回实际响应。包含分派、编码、消息传输、浏览器渲染和自动化往返，无法拆分为通常的端口直连耗时。CRM 在新页面首次导航，核对 10 家公司，展开第一家，确认联系人可见，再等两帧。浏览器进程树在 CRM 检查后采样，排除自动化驱动和容器服务。RSS 求和可能重复计算共享页。WebKit 包括 MiniBrowser、WPEWebProcess 和 WPENetworkProcess。

|每格 n=1，无 P95|CRM 可操作 ms|进程数|浏览器树 RSS / PSS MiB|已有 IDLE 的原页可见 ms|
|---|---:|---:|---:|---:|
|Chromium 156.0.8078.79 B|1268.709|9|578.785 / 307.826|未重复|
|Chromium 156.0.8078.79 C|994.098|9|573.539 / 303.282|472.851|
|Linux WebKit 26.5 C|2507.936|3|414.469 / 314.440|358.900|
|Linux WebKit 26.5 B|1652.023|3|399.828 / 299.979|未重复|

WebKit 的 C 样本比 B 慢 855.913 ms，Chromium 方向相反。未测通常端口直连的浏览器分位数。不能用 CRM 回环 HTTP 参考线评价上述观察。

C 的两次原页试验均从空列表开始。从驱动发出推送指令到 50 条未读、主题次序、每行布局、首行视口及两帧确认。均在 1000 ms 观察窗内完成，未删失。每次只有一个 IMAP 会话、一批信头和标志、一次增量列表 GET，零重导航，恢复 IDLE。原始请求列表最后一个 changes 等待随页面关闭，未记成功响应。未访问真实账号，无正文或附件下载。

## 边界

|项目|结论|
|---|---|
|原生已有 IDLE 的原页|沿用 [RC3c 40/40 在 1000 ms 内](LIVE.md)，不与本次容器两例合并|
|原生 IDLE 冷启动|既有 Chromium / WebKit 各 n=20，P95 1384.311 / 1022.212 ms 均超过 1000 ms。容器冷收件未测|
|万封争用前台可操作|[RC3b](RECEIVE50.md) n=20，P95 2066.515 ms 超过 1500 ms。RC3c 未测|
|新版 macOS 原生|未实装，旧版现装保留|
|Apple Silicon|未验架构及性能|
|Mac Docker|未构建或验证|
|Safari|未测|
|VoiceOver|未测|
|真实缩放|未测|
|Codex MCP 实际宿主|未测|
|Hermes 实际宿主|未测|
|真实授权及 IMAP / IDLE|未测，SMTP 配置不证明可收件|
|长期 IDLE|未测|
|长期能耗和硬件唤醒|未测|
|PowerShell|未测|
|独立签字|未取得|
|妙搭|可选，未接真实租户|

## 复核

从包含本补证的检出目录运行。前两条只用标准库，无需启动容器或业务程序。核对 tar 另需本机归档文件。

```sh
cd /workspace/cold
sha256sum -c SHA256SUMS.txt
python benchmarks/docker_live_report.py | cmp - benchmarks/results/live-docker/summary.json
python benchmarks/docker_live.py verify /workspace/Workbench-6.1.0-live-7000a15.zip /workspace/Workbench-6.1.0-live-7000a15-linux-amd64.tar
python -I benchmarks/verify_artifacts.py --plan /workspace/next/github-35eefd4.zip --tar /workspace/Workbench-6.1.0-plan-35eefd4-linux-amd64.tar
```

本机采集命令如下，构建和回载命令见对应日志。复核已有证据不必重测。比较使用固定镜像 ID 及只读驱动目录。新执行的时间戳和种子摘要会变化，`--packet` 拒绝覆盖已有文件。标准输出和错误分别留存。格式化仅涉及新证据脚本，采样 worker 和判据保持原版。

```sh
bash benchmarks/docker_live_smoke.sh /workspace/next/live/candidate
packet=/workspace/next/live-docker/synthetic.b64
HOME=/workspace/next/home python benchmarks/docker_live.py compare --source /workspace/next/rc2 --python /workspace/rc/bin/python --driver /workspace/driver --packet "$packet"
( . /workspace/next/live/env && python benchmarks/docker_live_page.py "$packet" )
```

[项目事件记录](events.jsonl)是步骤摘要。原始数据来自服务计数器、HTTP、浏览器和测试程序输出。没有采集完整平台事件流，未宣称独立验收或正式发布。
