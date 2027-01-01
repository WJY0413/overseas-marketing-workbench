# Workbench 6.1.0 RC2 夜间验收收束

**保留 RC2，整体未通过。** 万封收件箱在可重复的 CPU 争用下未达到 P95 ≤ 1,500 ms。Docker 中 CRM 基本浏览确实避开了业务核心，但同一轮打开模板仍会承担首次加载。正常顺序下，CRM、发送记录和模板三页合计 P95 还有回退。两项可逆试验都没有足够的收益，不纳入程序。本次只增加证据、测量与校验工具，未改运行代码、安装器、插件、镜像或默认配置。

[原轮复核](COLD.md) · [原始回归与历史观测](results/cold/) · [本轮原始样本与日志](results/checkpoint/) · [重新计算的分位数](results/checkpoint/summary.json) · [安装与镜像记录](results/checkpoint/identity.json)

## 固定对象

|对象|固定来源或本次核对的 SHA256|
|---|---|
|保留的旧 RC|[7b9a3ad9b17361ea5642891f1359d4f0a1e2799d](https://github.com/WJY0413/overseas-marketing-workbench/tree/7b9a3ad9b17361ea5642891f1359d4f0a1e2799d)|
|6.1.0 RC2 应用|[cbd50b2a4973de09966a77ff020f5ba5a29e1bf4](https://github.com/WJY0413/overseas-marketing-workbench/tree/cbd50b2a4973de09966a77ff020f5ba5a29e1bf4)|
|RC2 交付快照|[7bc17bd15709fff14089ede4d91dc41891b0c588](https://github.com/WJY0413/overseas-marketing-workbench/tree/7bc17bd15709fff14089ede4d91dc41891b0c588) · 本次在 /workspace/cold 的 codex/6.1.0-coldpath 分支补证|
|[GitHub 快照 ZIP](https://github.com/WJY0413/overseas-marketing-workbench/archive/7bc17bd15709fff14089ede4d91dc41891b0c588.zip)|9f6bb4aab273d8bbb1556d87139e2a9bb9a28be2d043dd84c14af6d8689d0a29|
|原环境 git archive ZIP|715282f954de8a99f6787840907304e2f69054469dde950d4690b8ea2f51d75a|
|[交付快照的 SHA256SUMS.txt](https://github.com/WJY0413/overseas-marketing-workbench/blob/7bc17bd15709fff14089ede4d91dc41891b0c588/SHA256SUMS.txt)|317d6f4de0d142fabaf2f5bcf6d2431166d98cb29ce5ac2aba86a01e04fe640a|
|Linux 实装、源码与镜像共有的 82 文件清单|887c80a87e30a07dd3715e7c21b50ec49702fc625b6066c55de8bebe2f847a07|
|Linux amd64 镜像 ID，配置摘要|sha256:b55b2779901ca44381c37383408c51b4419ac30a76fde2f6fcf8e4554ccb8b9c|
|原环境 docker image save，221,064,704 字节|4c031d5d721febf87900dfac64186bef37c70ee03fbb892e3b7c402de88b9585|

GitHub 下载件在 /workspace/round3/source-7bc17bd.zip，本地包为 /workspace/Workbench-6.1.0-coldpath-7bc17bd.zip。两包的目录前缀和封装不同，去掉顶层前缀后 266 个文件内容完全相同，其中清单覆盖其余 265 个。自动生成的 ZIP 若将来重打包，需另核清单与内容。新增证据后的根目录清单仅对应补证提交。

Linux 实装为 /workspace/night/native-fixture，镜像导出件为 /workspace/Workbench-6.1.0-coldpath-7bc17bd-linux-amd64.tar。两者只保留在原云环境，没有公开下载地址或镜像仓库发布。直接在断网、只读临时容器中比对程序，再[离线复核](results/checkpoint/files.txt)导出包全部 11 层及配置。共有文件涵盖 app/、desktop.py、VERSION、requirements-py312.lock 和 workbench_mcp.py。另核对 Linux 的两个生成入口和三份暂存插件文件，详见 identity.json。没有把虚拟环境、生成缓存、用户目录计入源码相等性，也没有将 Linux 入口摘要当成 Mac 实装证明。

## 争用下万封收件箱

同一 Debian 13 x86_64 云实例，Linux 6.18.64、Xeon Platinum 8573C，可见 5 CPU，cgroup 配额 400000 / 100000 和 16 GiB。原生应用和驱动 Python 3.12.14，psutil 7.2.2，Playwright 1.62.0，无头 Chromium 156.0.8078.79。Docker Engine 29.9.2，镜像 Python 3.12.16。共享主机仍有噪声。下表时间均为毫秒，分位数取最近秩。各阶段先逐样本求差再取分位数，不能把分位数相加。

每组 20 对，AB、BA 轮换，同一浏览器、解释器、合成库，单个后台进程对 1 MiB 固定数据持续执行 zlib 级别 1 压缩。主对照中每轮负载进程 CPU 秒除以实耗秒的 P50 为 0.973 / 0.960。它提供可重复的约一核负载，和先前键盘测试偶发重叠的 [1,534 ms](results/cold/concurrent.json) 不同，不能直接相减。无同步请求、无系统缓存清理、无业务预热。每次新的服务进程和浏览器上下文，页面已创建，计时从启动服务至健康检查通过、打开 /inbox、查到 50 行且刷新按钮可用，含自动化往返。随后检查首行和按钮有可见布局。未计浏览器自身冷启动及联网取信。

|[主对照](results/checkpoint/initial.json)，P50 / P95|旧 RC|RC2|
|---|---:|---:|
|启动至健康检查成功|967 / 1,103|993 / 1,269|
|导航请求到响应首字节|169 / 269|29.5 / 62.5|
|导航开始至 load 结束|461 / 680|336 / 430|
|健康检查成功至可操作检查|766 / 1,039|573 / 767|
|启动至可操作检查|1,587 / 2,113|1,476 / **1,984**|
|超过 1,500 ms|12 / 20|10 / 20|
|服务 CPU 时间，取样在可操作检查后|1,060 / 1,340|960 / 1,180|

RC2 在 11 / 20 对中更快。它的 10 次超时样本中，就绪 P50 为 1,079 ms，之后到可操作检查为 703 ms。其余 10 次分别为 403 和 474 ms。按结果分组只能帮助定位，不能证明因果。即使首字节很快，启动、导航及浏览器检查仍共同影响尾部。没有将浏览器时间或健康检查从验收线中扣除。

|主对照首屏检查后，MiB，中位 RSS / PSS|旧 RC|RC2|
|---|---:|---:|
|单个 Workbench 服务进程|28.64 / 25.53|27.05 / 23.94|
|驱动子进程中名称含 chrom 的浏览器进程树|569.16 / 299.80|565.36 / 296.33|

浏览器与服务分开取样，不含 Playwright 驱动及负载进程。进程树 RSS 会重复计算共享页，PSS 按比例分摊。此处为前台打开一页后的瞬时值，不代表后台静置或全部模块。每条原始记录保留浏览器进程数和字节数。

**试验一，减少两项静态资源请求。** [另 20 对](results/checkpoint/assets.json)只在一次性检出里内联相同邮件 CSS 与 PNG。未改 RC2 的 P50 / P95 为 1,263 / 2,262，试验为 1,571 / 2,771，仅 7 对更快。就绪 P95 本身从 1,382 波动至 2,053，不能归因于后续页面资源。没有采用内联方案。两组未改 RC2 分别有 10 / 20 和 8 / 20 超线，合计 18 / 40，描述性 P50 / P95 为 1,398 / 2,255。两组分别失守，合计不替代分组，且不混入无额外负载的通过样本。

## Docker 完整加载与动作顺序

复用已构建的 [两份镜像与逐请求记录](results/checkpoint/docker.json)，分别在无外网、只读根目录、临时目录和临时数据卷下工作。各自使用同种子生成 1,000 家公司、1,000 位联系人、100 份 8 KiB 草稿、一个合成发件账户。关闭后台收件、退信扫描和外发。每种顺序 5 对 AB/BA 交错服务新进程，容器已启动，不包含 Docker 守护进程或解压。常规顺序为首页、收件、通讯录、Dealer CRM、发送记录、模板、设置、计划器。另组把模板排到第一，其余顺序不变。模板首次之后立即再读 3 次。HTTP 计时为回环请求至完整读完 200 响应，无浏览器渲染。P95 在 n=5 时等于最大值。

|P50 / P95，ms|常规旧 RC|常规 RC2|模板优先旧 RC|模板优先 RC2|
|---|---:|---:|---:|---:|
|服务就绪|594 / 868|438 / 494|564 / 791|396 / 419|
|CRM 首读|1,421 / 1,695|17 / 22|65 / 205|35 / 39|
|模板首读|28.5 / 43.6|1,527 / **1,812**|1,282 / 1,416|1,233 / **1,653**|
|模板暖读，n=15|7.1 / 18.1|8.6 / 18.9|8.0 / 13.9|7.6 / 14.9|
|CRM、发送记录、模板首读之和|1,481 / 1,749|1,550 / 1,844|1,435 / 1,567|1,284 / 1,700|
|八页首读之和|2,031 / 2,192|1,628 / 1,984|1,911 / 2,188|1,416 / 1,801|
|就绪加八页首读之和|2,659 / 2,899|2,066 / 2,479|2,500 / 2,753|1,835 / 2,187|

每轮先合计，排除暖读和请求间隔。两种顺序下均仅 3 / 5 对的八页首读总时间缩短。模板优先时，旧版也需约一秒加载业务核心，CRM 则已暖。常规顺序中，旧版把大部分费用付在 CRM，RC2 延至模板。前几个页面获益，但三页组合无法证明更快。前一轮 [Docker 基准](results/cold/new-docker.json) 各页夹有 10 次暖读，CRM 与模板首读 P95 为 15.5 和 1,525 ms。本轮换序诊断改变了暖读安排，保留两组独立结果。

|单个服务进程，中位 RSS / PSS，MiB|旧 RC|RC2|
|---|---:|---:|
|常规顺序就绪|34.79 / 28.85|34.52 / 28.56|
|到 CRM|79.32 / 73.35|35.92 / 29.96|
|到模板|79.38 / 73.40|76.00 / 69.99|
|八页后，另等 0.5 秒数值相同|79.90 / 73.93|**76.27 / 70.26**|
|模板优先，八页后|84.76 / 78.81|78.56 / 72.55|

八页后在常规顺序节省 3.63 MiB RSS，CRM 时的差距大部分随核心激活消失。此处的全载指八个入口均已访问，不含真实同步、导入、群发、浏览器或 Docker 宿主。0.5 秒仅观察短时回落。没有新增全载 RSS 或模板上限。

**导入诊断。** 另取每版本 1 次有探针的常规访问，排除在分位数之外。原始 trace 中各项依次为模块名、耗时 ms 与 RSS 增量字节。RC2 的 app.main 导入约 1,121 ms、+38.14 MiB，内含 FastAPI 349 ms、+13.52 MiB，SQLAlchemy 237 ms、+10.91 MiB，app.models 166 ms、+2.91 MiB。启动恢复另约 72 ms、+1.70 MiB。嵌套值不可相加。首次重路径集中在框架、模型和路由初始化。将模板读绕开核心只会让后续动作再次承担首次激活，未另建业务写路径，也未预热。

**试验二，缩减调试位置信息。** [同一个 RC2 镜像跑两侧](results/checkpoint/ranges.json)，只在试验侧的服务子进程设置 PYTHONNODEBUGRANGES=1。常规顺序八页后中位 RSS / PSS 从 76.27 / 70.29 变为 75.88 / 69.93 MiB。模板首读 P95 在常规顺序从 1,489 增至 1,727 ms，在模板优先时从 1,643 降至 1,272 ms。延迟方向不一致，收益约 0.39 MiB RSS，且会减少异常定位信息。保留原配置。

## 同一应用的验收矩阵

应用、入口和插件未改。沿用 [原轮](COLD.md) 数据，以两个标准库脚本复算，不把同一数据重复计数。历史脚本中的空闲及 CRM 参考线仅供对照，不扩展成全载验收要求。

|项目|状态与范围|依据|
|---|---|---|
|万封本地信头及万张名片|串行、无额外负载交错组通过，各 20 次，P95 1,401 / 1,341 ms。偶发重叠和本轮两组受控争用均未过 1,500 ms|[串行](results/cold/newlarge.json) · [交错](results/cold/final-abba.json) · [受控](results/checkpoint/summary.json)|
|界面切换及静置|真实链接 100 次，第二帧 P95 80.1 ms，低于 100 ms。60 秒无新增页面请求，服务 CPU 和存储读写未测到增量，主线程自愿切换 2 次|[浏览器](results/cold/newlarge.json)|
|无后台收信，服务空闲和八页后|12 秒空闲均 1 线程、CPU 采样增量 0。Linux RSS / PSS 从 26.28 / 23.77 至 68.06 / 65.46 MiB，Docker 从 34.34 / 28.52 至 76.25 / 70.41 MiB。另测 Linux Chromium 树八页后 PSS 469.69 MiB，n=1，未记该次树 RSS|[原生](results/cold/new-linux.json) · [Docker](results/cold/new-docker.json)|
|收件、补拉、线程、未读、附件|合成通过。Chromium / Linux WebKit 各一次，点击刷新至 50 封显示 677 / 685 ms，均低于 1,000 ms。正文、附件按需取回。断线新增 4 封补齐，UIDVALIDITY 切换隔离旧 UID|[回环协议与浏览器](results/cold/mail.json) · [WebKit](results/cold/webkit.json)|
|后台同步对照|同一假 IMAP 账户、积压 50，各 1 次。手动立即刷新 / IDLE 启用，启动至本地可查 377 / 514 ms，第 51 封 126 / 188 ms。RSS 30.0 / 31.2 MiB，12 秒服务 CPU 增量和主线程自愿切换均为 0，连接总数 2 / 1。未含人工延迟|[本地可查](results/cold/idle.json)|
|审批和防重发|仅 mock 与回环 STARTTLS sink 通过。接受后丢失最终 250，重启并跨 MCP、Hermes、页面核验同一操作，仍为“接受状态未知、待核实”，sink 仅接受一次|[协议测试](../scripts/test_protocol610.py) · [回归记录](results/cold/tests.txt)|
|轻量通讯录与指定客户库|本地保存、查重、分组和指定 SQLite 来源按字段映射、搜索、分页通过。外库样本逐字节未改，未选择真实库|[来源隔离](../scripts/test_mail610.py) · [用例清单](results/cold/tests.txt)|
|Codex MCP 与 Hermes|Linux 独立安装 stdio 可列举 9 个只读工具。共享接口、草稿与获批排队、重启幂等和插件注册夹具通过。未改全局配置，未对本候选做真实客户端宿主联调|[实装冒烟](results/cold/smoke.txt) · [回归](results/cold/tests.txt)|
|Apple 风格前端|Chromium 与 Linux WebKit 26.5 键盘、焦点、未读语义、嵌套联系人与窄屏回排通过。320–640 CSS 像素的回排不覆盖真实 200% 缩放|[键盘记录](results/cold/keyboard.json)|
|CRM、历史和兼容性|10 个 HTTP 结果与 23 个稳定字段一致，NO-GO 和旧版重开通过。v6.0.5 合成样本两次重启核对 8 表，其中 2 表为空。未验证真实迁移|[前后差异](results/cold/compare.json) · [升级](results/cold/upgrade.json)|
|Linux 原生与 Docker|独立安装、拒绝重复安装与第二实例、断网只读镜像默认 CMD 通过。空库浏览基础页面后核心仍未激活，模板页才激活。此次另核验制品|[入口](results/cold/smoke.txt) · [文件](results/checkpoint/files.txt)|
|回归合计|318 项中 317 通过，PowerShell 1 项跳过。测试清单为摘录，省略弃用警告|[Linux 清单](results/cold/tests.txt)|

**未验与限制。** 现装 Mac 是旧 RC，未替换。RC2 的 Apple Silicon 原生安装、Mac Docker、首次 CRM 与完整负载、当前 Hermes 宿主和 Codex 真实接入、Safari、VoiceOver、实际 200% 缩放、Windows PowerShell、长期功耗与硬件唤醒均未验。无真实账户授权、飞书租户 IMAP 或长期 IDLE 证据。SMTP 配置不能证明收信能力，无实际对外投递。妙搭为可选项。以上数据由同一集成人采集与复算，无独立审查签字。短窗口 CPU 采样分辨率和上下文切换不能替代能耗及硬件唤醒测量。

## 复核命令

从含本报告的检出目录执行。前 3 行仅查已保存数据，无须浏览器、容器或账户。最后两行使用原云环境现存文件。[脚本](verify_artifacts.py)只认记录中的固定文件，不装载镜像，不解包到磁盘，不访问 profile。

```sh
sha256sum -c SHA256SUMS.txt
python3 -I benchmarks/verify_cold.py | cmp - benchmarks/results/cold/summary.json
python3 -I benchmarks/checkpoint_report.py | cmp - benchmarks/results/checkpoint/summary.json
python3 -I benchmarks/verify_artifacts.py /workspace/round3/source-7bc17bd.zip
python3 -I benchmarks/verify_artifacts.py /workspace/Workbench-6.1.0-coldpath-7bc17bd.zip \
  --fixture /workspace/night/native-fixture --tar /workspace/Workbench-6.1.0-coldpath-7bc17bd-linux-amd64.tar
```

测试驱动依赖见 [环境说明](REPRODUCE.md) 和 [原轮准备步骤](COLD-REPRODUCE.md)。本次应用解释器为 /workspace/rc/bin/python，旧版位于 /workspace/rc7，RC2 位于 /workspace/cold，已在安装时编译固定模板。容器只读挂载 /workspace/driver，其中 psutil 7.2.2 和 [原测量驱动](https://github.com/WJY0413/overseas-marketing-workbench/blob/a2cfd0129b8bf914c5250d824b93ade473aa34dc/benchmarks/measure.py) 独立于镜像。驱动 SHA256 为 e79029fa6309c87a45da4f7676ba0360ae1c66a66d7ac55388f6af8a05c99a8d，与当前仓库版本差异在 Darwin 计数和权限异常处理。以下等价命令仅供隔离复现实验，使用已备好的本地镜像和 Python 驱动。各组单独跑完后再开始下一组。新目录保留在临时路径，不覆盖原始输出。

```sh
set -eu
umask 077
lab=$(mktemp -d)
mkdir "$lab/home"
app=/workspace/rc/bin/python
old=7b9a3ad9b17361ea5642891f1359d4f0a1e2799d
rc2=7bc17bd15709fff14089ede4d91dc41891b0c588
git worktree add --detach "$lab/before" "$old"
git worktree add --detach "$lab/after" "$rc2"
git worktree add --detach "$lab/assets" "$rc2"
python benchmarks/asset_experiment.py "$lab/assets"
for d in before after assets; do
  (cd "$lab/$d" && "$app" -m compileall -q app)
done
(cd "$lab/after" && "$app" -m app.views)
(cd "$lab/assets" && "$app" -m app.views)
HOME="$lab/home" python benchmarks/contended.py "$lab/before" "$lab/after" --python "$app" >"$lab/initial.json" 2>"$lab/initial.txt"
HOME="$lab/home" python benchmarks/contended.py "$lab/after" "$lab/assets" --python "$app" >"$lab/assets.json" 2>"$lab/assets.txt"
before=sha256:0cb51f5689783dbca7fe682667fdfe348c26be5ff73781227ce70c37c82fea7d
after=sha256:b55b2779901ca44381c37383408c51b4419ac30a76fde2f6fcf8e4554ccb8b9c
python benchmarks/docker_probe.py "$before" "$after" --driver /workspace/driver >"$lab/docker.json" 2>"$lab/docker.txt"
python benchmarks/docker_probe.py "$after" "$after" --reduced-ranges --driver /workspace/driver >"$lab/ranges.json" 2>"$lab/ranges.txt"
```

本次使用的本地标签为 wb:rc 和 wb:night，运行按 image inspect 返回的 ID 固定。导出仅执行一次 docker image save -o /workspace/Workbench-6.1.0-coldpath-7bc17bd-linux-amd64.tar wb:night。[首次容器尝试](results/checkpoint/docker-first-attempt.txt)在添加驱动路径前导入 psutil 失败，未产生有效测量。只调换驱动导入顺序后重跑。首次常规对照采集时尚无缩减调试信息开关，复算按未设置处理，后续试验显式记录该字段。各 txt 进度列依次为组别（仅 Docker）、轮号、before、after，列顺序固定，实际执行顺序按 JSON 中每对键的先后记录。[项目事件](events.jsonl)是手工检查点，未取得完整平台原生事件流。

本轮到此收束并保留 RC。未改 main、旧候选、生产库、真实邮件、现装 Mac、全局插件、权限及服务配置。没有操作用户桌面、发版或对外发信。完全消除首次业务核心成本需要进一步拆分共享数据模型及恢复路径，超出本次有证据的最小改动范围。争用目标继续记为未通过。
