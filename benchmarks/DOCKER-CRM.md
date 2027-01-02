# Workbench 6.1.0 · Linux Docker 首次 CRM 页面可操作时间

**RC3c 在 Linux WebKit 的 P95 为 1696.212 ms，较 RC3b 慢 92.377 ms。在 Chromium 的 P95 为 1324.452 ms，较 RC3b 快 63.746 ms。** 两引擎方向不同，配对也有波动，无法据此认定稳定改善或归因于应用变化。本轮只补足首访页面计时，没有设定验收阈值。

[完整样本](results/docker-crm/samples.jsonl) · [预设顺序、机器与镜像](results/docker-crm/design.json) · [逐次开始与结束日志](results/docker-crm/attempts.jsonl) · [逐次计时简表](results/docker-crm/run.txt) · [分位与配对复算](results/docker-crm/summary.json)

|Linux 无头引擎|版本|实测 / 预定|失败 / 删失|P50 ms|P95 ms|最大值 ms|P95 样本编号|
|---|---|---:|---:|---:|---:|---:|---:|
|WebKit 26.5|RC3b|20 / 20|0 / 0|1346.463|1603.835|1764.707|2|
|WebKit 26.5|RC3c|20 / 20|0 / 0|1452.330|1696.212|1827.570|4|
|Chromium 156.0.8078.79|RC3b|20 / 20|0 / 0|1109.119|1388.198|1923.209|41|
|Chromium 156.0.8078.79|RC3c|20 / 20|0 / 0|1064.902|1324.452|1417.866|54|

- 共 80 个独立冷试，80 次均成功完成首次 CRM 导航、展开首家公司和验证可见联系人。每次只请求 CRM、样式表与图标，逐项返回 200，页面错误为零。没有补抽、重试、删去最慢值或混入历史观测。样本编号为全局执行次序。
- WebKit 的 C 在 10 / 20 个配对中更快，P50 增加 105.867 ms。Chromium 的 C 在 12 / 20 个配对中更快，P50 减少 44.217 ms。每格 20 次的 P95 是次高值。Chromium B 的最大值 1923.209 ms 保留在原始数据。
- 此前 [WebKit 单次观测](results/live-docker/page.jsonl)为 B 1652.023、C 2507.936 ms，未并入分位数。此前 C 的 16.723 ms 仅是同步关闭时的容器内首访 CRM 回环 HTTP P95，测量到响应体读完。此次有一个空箱 IDLE 会话，测量到浏览器可操作，含转发开销。
- 原始样本文件 SHA256 为 `edc4181744f0b3bbb184c76814ebd5a94e3e9c78cb0cba3dde2ae92a45d28d1a`。序列日志及设计文件的 SHA256 见复算结果。

## 固定候选与环境

- 原隔离分支 `codex/6.1.0-coldpath`。本次证据的父提交为 `0a3f0970aac6d1bbcedaa186bede4c9e6239310e`。[此前容器证据](LIVE-DOCKER.md)固定在 `7ed6344c98beff1db7258fe38a5c67aff2565857`。产品程序、数据库格式、模板、恢复和审批逻辑没有改动。
- RC3b（B）为 `35eefd4921588d851afee4e2290b3b48622b203c`，源码目录 `/workspace/next/fixed-plan`。镜像 ID 为 `sha256:2b8574faa4cb6cc83d115b16afd8ae86dd2af6da3c00b077b43c03630763693b`。`/workspace/Workbench-6.1.0-plan-35eefd4-linux-amd64.tar` 的 SHA256 为 `a204eeafb0b6ce40af0412a27433501e9687468885fd4d1c1b0a2c7389401d5e`。
- RC3c（C）为 `7000a15e161f81d97206bcac4ead3bba32348328`，源码目录 `/workspace/next/live/candidate`。镜像 ID 为 `sha256:dad07910e6d10b55a95b481ffefabf38db8b8a5fe9916faea648758f76551b8d`。`/workspace/Workbench-6.1.0-live-7000a15-linux-amd64.tar` 的 SHA256 为 `2e2fb29140ab2a31775f8f1910db156d4434af81863f20a2d4028e1b7a3f87af`。
- 两个 linux/amd64 镜像均按 ID 直接运行。逐一检查已有镜像层、制品摘要。没有构建、导入或覆盖。Debian 13，Linux 6.18.64 x86_64，Xeon Platinum 8573C，可见 5 CPU，配额 4 核、16 GiB，Docker 29.9.2，容器 Python 3.12.16，驱动 Python 3.12.14、Playwright 1.62.0、psutil 7.2.2。
- 复用 `/workspace/next/live-docker/synthetic.b64`。原合成 SQLite 快照 1,978,368 字节，SHA256 为 `6a7d93c05f8a188b4db40159abb2b5ad76a7d398f07076fc0364e7dbe613dc38`。含 1,000 家公司、1,000 位联系人、100 份各 8 KiB 的草稿和一个假发件账户。每次还原同一快照至容器内临时目录。没有使用真实数据、授权账号或外发邮件。

## 冷试和计时边界

1. [执行顺序](results/docker-crm/design.json)在第一次浏览器导航前写入，先 Linux WebKit，后 Chromium。前者按 CB、BC 循环 10 次，后者按 BC、CB 循环 10 次。每个引擎每版预设 20 次，串行测试。两引擎分开时段运行，不能将差值全归于引擎。没有预设 CRM 可操作时延门槛。
2. 每次新建只读容器、应用服务、无头浏览器、上下文和 1280 × 800 页面，不保留浏览器用户配置。宿主文件缓存不清空。新容器先完成数据库还原与服务启动，确认健康、完整业务核心未激活，一个本地合成 IMAP 账号已进入空箱 IDLE。等待浏览器启动和页面创建后才开始计时。此处是新进程的首次页面访问，排除冷开浏览器、容器和服务的时间。
3. 沿用 [原页面夹具](docker_live_page.py) 和原转发逻辑，只给测试入口增加 `crm_only` 开关，跳过计时后的收件访问和推送。启动计时后，首次导航至 `/crm?library=dealer`，确认 10 家公司和首个可见的公司摘要。通过原来的 DOM click 展开首家公司，验证展开区域内首位联系人可见，再等两次 requestAnimationFrame 返回后停表。包含自动化往返，不含停表后的进程树取样及清理。没有测表单保存、后续切换或暖读。
4. 浏览器位于容器外。测试仅允许同源 GET，通过 Playwright 拦截、Docker 标准输入输出、JSON 和 Base64 转发到容器内回环 HTTP。页面、CSS、图标均为应用实际响应。未发布端口。转发和渲染的成本包含在观察值内，无法从本轮单独分离，不能通过减去历史 HTTP 时间估算。无法据此推算普通直连或 Safari 的 P95。
5. 每组按最近秩取第 10 / 19 项。分组保留最慢值、原顺序、相邻配对差值和对应样本编号。每次外层 wall_ms 还含启动、检查和清理，不能替代 crm_checked_ms。测试是共享宿主上的短期观察，分位差与配对表现分别报告。

## 复核与保留缺口

[数据复算](docker_crm_report.py)仅依赖 Python 标准库和仓库内的分位函数，逐条比对尝试记录、原始样本、计时值、镜像与夹具摘要。以下命令不运行容器或浏览器。

```sh
cd /workspace/cold
sha256sum -c SHA256SUMS.txt
python benchmarks/docker_crm_report.py | cmp - benchmarks/results/docker-crm/summary.json
```

[采集器](docker_crm.py)使用既有 Linux 无头环境 `/workspace/next/live/env`。完整采集命令已在 design.json 冻结，采集器拒绝覆盖输出。先前仅检查引擎路径时，同步 Playwright 驱动退出报 TargetClosedError，当时没有启动浏览器或计时。正式采集沿用原异步夹具。[引擎输出](results/docker-crm/engines.txt)保留现有环境跳过宿主依赖检查的提示。记录范围限本轮程序输出和[项目事件摘要](events.jsonl)，没有采集完整平台事件流。

|项目|保留结论|
|---|---|
|Linux 万封万名片争用|[同期 B、C 均通过](LIVE-CONTENTION.md)，C 的 P95 1364.114 ms，20 对中仅 8 对更快，不能认定稳定改善。B 的历史 2066.515 ms 仍未过|
|[原生冷 IDLE](LIVE.md)|Chromium 和 Linux WebKit P95 分别为 1384.311、1022.212 ms，均超 1000 ms|
|[Docker](LIVE-DOCKER.md) 全载服务|RSS / PSS 中位数 77.31 / 71.06 MiB，没有预设门槛|
|新版 macOS 原生安装|未验，旧版现装保留|
|Apple Silicon|待验|
|Mac Docker|待验|
|Safari|待验，Linux WebKit 不能代验|
|VoiceOver|待验|
|真实缩放|待验|
|真实授权 IMAP|待验|
|长期 IDLE|待验|
|长期能耗和硬件唤醒|待验|
|实际 Codex MCP 宿主|待验|
|实际 Hermes 宿主|待验|
|PowerShell|待验|
|独立签字|未取得|
|妙搭|可选，未接实际租户|

以上保留项均未重测。只关闭此次 Docker CRM 样本缺口，保留原候选，未合并或发布。
