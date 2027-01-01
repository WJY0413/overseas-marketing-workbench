# Workbench 6.1.0 RC3c · 已打开的收件页自动显示新信

**原页自动显示在本轮 Linux 合成试验中通过。保留独立候选，整体没有通过验收。** 对照是固定 RC3b。已有 IDLE 连接更新索引后，用户停留在当前收件页，无需点击、重载或重导航。实际托管账户及 Mac 仍待另验。

- **原页。** 新版 Chromium 的 P50 / P95 为 231.023 / 300.457 ms，Linux WebKit 为 267.853 / 308.578 ms。两个浏览器各 20 / 20 在 1 秒内显示完整列表，40 次均未发生原页导航，每次只有一批信头、一个 IMAP 会话、一次额外本地列表请求。同期 RC3b 各 0 / 20，原页均空至观察截止，不能估算有限 P50 或 P95。随后另行确认访问均能显示 50 封。没有用后台入库时间替代显示时间。
- **手动刷新。** 未启用后台收信时，两版各 40 / 40 在 1 秒内完成，无额外通知请求。另在两个浏览器实际操作「刷新」验证已启用 IDLE 仍可手动同步。手动操作原有的独立会话仍存在。
- **驱动立即重看。** 该场景按原方法在收到重新进入 IDLE 的信号时主动访问页面。RC3c 辅助重看均达线，但 Chromium / WebKit P95 比同期 RC3b 分别高 26.697 / 79.207 ms。40 次均观察到自动更新请求和重导航同时发生，存在一次本地列表请求的额外成本。不能由此证明全部差值的原因。此场景独立于原页免操作结果。
- **IDLE 冷启动未过。** 新候选 Chromium 和 WebKit 的 P95 分别为 1,384.311 / 1,022.212 ms，只有 6 / 20 和 16 / 20 在 1 秒内可见。同期 RC3b 分别为 10 / 20 和 17 / 20。新版尾部分位略低但达线比例降低，不能宣称冷启动改善。保留旧版原测的两项失败。
- [候选 ZIP](https://github.com/WJY0413/overseas-marketing-workbench/archive/7000a15e161f81d97206bcac4ead3bba32348328.zip) · [320 条完整记录](results/live/samples.jsonl) · [计时 CSV](results/live/samples.csv) · [资源数据](results/live/cost.jsonl) · [复算结果](results/live/summary.json)。全样本 JSONL 的 SHA256 为 `33b571c863601ff4e1e0fb2dcdad403eff13d9f5396d0e204b74c87d97dd3d77`。

## 同机交错结果

每格每版各 20 次。P50 / P95 的单位为毫秒。达线列为不超过 1,000 ms 的样本数。

|浏览器|方式|RC3b P50 / P95|达线|RC3c P50 / P95|达线|RC3c P95|
|---|---|---:|---:|---:|---:|---|
|Chromium|原页自动|删失 / 删失|0 / 20|231.023 / 300.457|20 / 20|通过|
|WebKit|原页自动|删失 / 删失|0 / 20|267.853 / 308.578|20 / 20|通过|
|Chromium|手动刷新|472.655 / 732.263|20 / 20|460.889 / 596.853|20 / 20|通过|
|WebKit|手动刷新|464.902 / 681.449|20 / 20|504.242 / 581.933|20 / 20|通过|
|Chromium|驱动立即重看|438.730 / 556.460|20 / 20|438.349 / 583.157|20 / 20|通过|
|WebKit|驱动立即重看|386.131 / 420.526|20 / 20|387.399 / 499.733|20 / 20|通过|
|Chromium|IDLE 冷启|963.082 / 1,416.824|10 / 20|1,136.452 / 1,384.311|6 / 20|未过|
|WebKit|IDLE 冷启|850.001 / 1,062.046|17 / 20|897.908 / 1,022.212|16 / 20|未过|

### 原页可见与索引同步

|浏览器与版本|推送至重新进入 IDLE，P50 / P95|观察窗口，P50 / P95|截止时完整列表|未确认时间|本地列表请求总数|
|---|---:|---:|---:|---:|---:|
|Chromium RC3b|213.969 / 242.676|1,016.781 / 1,047.614|0 / 20|20 / 20|0|
|Chromium RC3c|233.182 / 279.783|1,005.222 / 1,010.160|20 / 20|0 / 20|20|
|WebKit RC3b|200.017 / 221.257|1,018.257 / 1,029.964|0 / 20|20 / 20|0|
|WebKit RC3c|214.462 / 240.371|1,007.283 / 1,017.738|20 / 20|0 / 20|20|

### 分段和配对

下表列出 RC3c 分段用时。触发前的服务健康检查没有计入手动刷新或驱动重看的可见时间。配对差先按同轮相减，再取中间两值的算术平均，负值表示本轮 RC3c 较快。不能由各列分位数直接相加推算总用时。

|浏览器|方式|启动至健康检查 P50 / P95|启动至首次 IDLE P50 / P95|本次导航至可见 P50 / P95|RC3c 减 RC3b 配对差中位数|RC3c 更快|
|---|---|---:|---:|---:|---:|---:|
|Chromium|手动刷新|725.554 / 901.485|—|—|-57.018|12 / 20|
|WebKit|手动刷新|379.920 / 505.838|—|—|+43.047|6 / 20|
|Chromium|驱动立即重看|757.306 / 919.154|778.288 / 948.297|210.292 / 305.958|+16.410|9 / 20|
|WebKit|驱动立即重看|388.367 / 498.871|395.605 / 515.298|166.014 / 259.433|+20.985|7 / 20|
|Chromium|IDLE 冷启|760.389 / 949.492|885.984 / 1,050.875|335.087 / 556.814|+93.149|7 / 20|
|WebKit|IDLE 冷启|393.953 / 493.415|495.649 / 589.367|405.249 / 495.809|+41.956|6 / 20|

## 同机短窗开销

与主计时分开采集。每引擎每版各一个可见窗口和一个合成隐藏窗口。下表 RSS / PSS 为窗口末端单次快照，单位 MiB。CPU 为窗口内计数增量，单位 ms。WebKit 浏览器三进程取自单独的同长度补测，服务和 HTTP 取自原窗口。

|引擎|页面|服务 RSS / PSS|服务 CPU|主线程自愿 / 非自愿切换|HTTP 请求数|浏览器树 RSS / PSS|浏览器 CPU|
|---|---|---:|---:|---:|---:|---:|---:|
|Chromium RC3b|可见 24.5 秒|36.29 / 35.24|0|2 / 0|0|561.21 / 294.39|190|
|Chromium RC3c|可见 24.5 秒|36.53 / 35.48|10|7 / 1|3|562.51 / 295.01|120|
|Chromium RC3b|模拟隐藏 12.0 秒|36.29 / 35.24|0|0 / 0|0|555.03 / 286.68|250|
|Chromium RC3c|模拟隐藏 12.0 秒|36.54 / 35.49|0|0 / 0|0|555.77 / 286.74|170|
|WebKit RC3b|可见 24.5 秒|36.30 / 35.26|0|1 / 0|0|373.23 / 271.07|20|
|WebKit RC3c|可见 24.5 秒|36.53 / 35.50|10|7 / 2|3|374.46 / 272.81|60|
|WebKit RC3b|模拟隐藏 12.0 秒|36.30 / 35.26|0|0 / 0|0|373.03 / 270.86|10|
|WebKit RC3c|模拟隐藏 12.0 秒|36.54 / 35.50|0|0 / 0|0|374.55 / 272.78|0|

在两个引擎的 24.5 秒可见窗口，RC3c 各新增 3 次本地等待续订、服务 CPU 增量 10 ms，未重读列表。RC3b 同口径服务 CPU 增量为 0 ms。两组服务端 PSS 单次差均约 +0.24 MiB。窗口结束时均有两个服务线程。12 秒模拟隐藏时，两版服务端均为 0 次新增请求、0 ms CPU 增量。可见及隐藏窗口均未测到服务实际存储读写字节增量。模拟隐藏后发布邮件，两版均保持一个 IMAP 会话，原页仍为空且没有新请求。恢复可见 1.5 秒后 RC3c 两个引擎都已显示 50 封，RC3b 两个引擎均仍为空。

## 变更边界与取舍

[改动对照](https://github.com/WJY0413/overseas-marketing-workbench/compare/8293b391fcbc96d87d1960f5dfb14858393277f3...7000a15e161f81d97206bcac4ead3bba32348328)只涉及 IDLE 监听、邮件路由、浏览器模板、定向测试和清单。版本号保持 6.1.0。RC3c 是本轮隔离候选名，未替换旧安装。退回原版可在独立目录使用 [RC3b 固定源码](https://github.com/WJY0413/overseas-marketing-workbench/tree/35eefd4921588d851afee4e2290b3b48622b203c)。本次没有新增数据库结构、授权、依赖、服务、插件或宿主配置。

1. **索引提交后唤醒。** [现有 IDLE 监听](../app/services/idle.py)在原来的同步事务成功返回、同步锁释放后更换内存版本标识。只维护一个显式配置的 IDLE 账户。异步等待者只保留事件、事件循环及一个不含邮件信息的随机版本值。无新 IMAP 会话、轮询线程、额外索引和通知队列。恰好 50 封时，原同步器的空尾批不会引发第二次列表更新。
2. **避免丢失通知。** [邮件路由](../app/features.py)在读取索引前取得版本值。检查旧版本和注册等待在同一把短锁内完成。即使提交恰在渲染和订阅之间，过期版本也会立即返回。等待期间不占用数据库连接或工作线程。只允许配置内的 IDLE 账户和同源收件请求。其他账户不订阅。旧的 Host、来源保护、审批、投递、恢复和退出流程都未修改。
3. **有界等待的成本。** 可见页面对本地 /inbox/changes 发起一个异步等待。客户端断开时取消，最长约 8 秒后返回当前版本，仍可见时续订。无变化时不重查 SQLite 或 IMAP，不重新渲染列表。这样可以限制带活跃页面退出时等待现有响应的时间，但可见页会有续订请求，按 8 秒估计每分钟约 7.5 次，无法宣称零请求。最多四个同时等待者，为交互操作留连接余量。容量不足或连接错误按 1 至 30 秒退避。超过四个同时可见窗口及退出尾延迟没有进行长时间压力验收。
4. **增量更新页面。** [客户端](../app/templates/_inbox_live.html)只按当前已提交的账户、搜索、未读和分页位置，重新读取一次最多 50 条的本地列表。复用原有渲染和转义，返回的是不带 item 的收件页 HTML。只合并列表节点，按本机消息 ID 复用已有行。保留读信面板、表单、焦点和滚动锚点。若原焦点移出当前页，保留原链接的键盘定位，离焦时移除。原锚点不在新结果中时尽量保持原滚动偏移。当前选中邮件即使移出前 50 条也不自动重读正文。
5. **可见性和隔离。** 页面隐藏、离开收件视图或切换账户时停止等待及重试。旧响应只有在原列表节点、当前请求、账户和筛选地址仍匹配时才允许生效。恢复可见时用旧版本追上变更。手动刷新保留原入口。这一轮没有将其他客户端的任意写入都改为推送事件。

## 方法与原始记录

- [固定设计](results/live/design.json)沿用[原首收顺序](results/receive50/design.json)。旧配对的位置分别映射为 RC3b 与 RC3c。每轮轮换 8 个浏览器与触发方式组合，相邻版本交错，10 次 AB 和 10 次 BA。每格每版 n=20，320 个新服务进程。各轮临时 HOME、数据目录、浏览器上下文和回环假服务器独立，复用无头浏览器引擎、系统缓存及同一套 RC3b Python 3.12.14 依赖。没有额外压缩负载，未控制共享宿主每秒算力。
- Linux 6.18.64 x86_64，Debian 13，Xeon Platinum 8573C，4 核配额，16 GiB。Playwright 1.62.0，Chromium 156.0.8078.79 和 Linux WebKit 26.5，1280 × 800。WebKit 沿用原环境的 /workspace/kit 及进程级设置，保留[驱动提示](results/live/driver.txt)。本轮没有操作桌面。
- [测试程序](live_receive.py)复用[原合成 IMAP](mail_flow.py)，只允许测试服务连接指定回环地址，不用真实 TLS、客户资料或邮件账户。同一账户的 UIDVALIDITY 为 90，UID 1 至 50。只拉取一批信头和必要标记，无正文或附件。为接入试验连接器，原夹具在启动时已导入收件模块。冷服务不等于冷开浏览器或冷文件缓存。
- 手动组从已开空页触发真实刷新按钮，服务器已有 50 封。IDLE 冷启组从创建进程开始，到健康检查和首次进入 IDLE 后立即由驱动打开收件页。驱动重看组从向已连接的空邮箱发布 50 封开始，服务器观察到重新进入 IDLE 后主动导航。这两组的驱动导航不能当成原页自动显示。
- 原页组从触发 EXISTS 开始，无点击、无重导航。原测试只在 1 秒后取样，无法测量毫秒级实际可见时间。本次在两版使用相同的只读 MutationObserver，计至 50 个主题按 UID 正确排列、50 个未读标记、每行有布局、首行主题进入视口，并跨两个绘制帧再次核对。包含浏览器驱动往返。保留至少 1 秒末次观察，之后独立打开页面检查索引内容，后者不计入自动显示。50 行需要滚动查看。
- 未在观察窗口确认布局的样本按右删失记录，CSV 可见时间为空。只在可确定最近秩时给出分位数，不用截止值、协议时间或重看时间填补。P50/P95 为第 10/19 顺位。P95 ≤ 1,000 ms 需要至少 19 次确认在期限内。单次未达线不会自动令 P95 失败。
- [逐次 JSONL](results/live/samples.jsonl)首行为环境和摘要，随后保留完整执行顺序。[CSV](results/live/samples.csv)保留逐样本计时。rearmed_ms 表示假服务器观察到客户端重新进入 IDLE，包含协议收尾，可能晚于索引提交和页面可见。notices 是本地等待请求次数，index 是本地非导航列表请求次数。两者均按整个样本统计，包含确认访问后发起的订阅。[汇总](results/live/summary.json)与[复算程序](live_report.py)可独立核查。

[开销原始记录](results/live/cost.jsonl)取自[独立脚本](live_cost.py)。不含用户账户或邮件，IMAP IDLE 在两个窗口均保持开启。可见窗口为空列表静置，合成隐藏窗口使用页面测试信号置 document.hidden 并触发 visibilitychange，未切换用户桌面或更改系统。从隐藏窗口结束再推送 50 封，隔 1 秒复查网络与页面，然后恢复可见性并等待 1.5 秒检查列表。此过程只验证页面的生命周期处理，不代表真实操作系统后台节流、休眠和恢复。

原窗口中 Chromium 取 9 个 Chromium 进程，WebKit 的名称过滤只取到 MiniBrowser，因此原 WebKit 浏览器数字不能代表整棵树。保留原始记录，另用[进程树脚本](live_webkit_tree.py)按父子关系跟踪 MiniBrowser、WPEWebProcess、WPENetworkProcess，独立采集[两版 WebKit 树](results/live/webkit-tree.jsonl)各一次同长度窗口。表中的 WebKit 浏览器数据取自后者，与原窗口非同时。未重测可见延迟。两种引擎均排除 Python 服务、驱动和假服务器。RSS 相加会重复计算共享页，PSS 按比例分摊。CPU 仅对窗口前后都存在的进程相减。主线程切换及短窗 CPU 有采样分辨率限制，不能当作硬件唤醒或能耗。各组只做一次，进程初始布局、缓存和调度均有波动，不将单次内存差归为精确的实现成本。

## 定向回归与保留项

|验收对象|结论与证据|
|---|---|
|通知和收件回归|[12 项通过](results/live/tests.txt)。包括订阅之前提交、跨线程唤醒、等待容量、断开取消、原 UID 换代、权限和只读路径。[新增单元测试](../scripts/test_inbox_live610.py)不接入账户。|
|交互保护|[Chromium 和 Linux WebKit 结果](results/live/views.jsonl)使用[真实表单和导航](live_views.py)。验证账户边界、跨站拒绝、筛选及未读参数、分页、切换账户时停更、通讯录往返、焦点和焦点行移出前 50 条。page_state 六项依次为正文节点、搜索焦点、输入值与选区、未提交勾选、选中行、滚动锚点。每个引擎自动更新期间沿用一个会话。另有用户主动打开正文和手动刷新各一个回环会话。正文抓取一次、附件零次。功能样本不计入延迟分位数。|
|万封争用|沿用 [RC3b 原记录](results/plan/contention.json)。Web 冷启动至可操作 P95 2,066.515 ms，高于 1,500 ms，n=20，6 次超线。没有重跑，不能从本次 50 封显示测试推断该项达线。|
|Linux Docker|沿用 [RC3b 同机记录](PLAN.md)，n=6。首次 CRM 回环 HTTP P95 17.989 ms，无浏览器可操作计时。浏览后服务 RSS / PSS 36.16 / 29.86 MiB，完整核心激活后为 77.16 / 70.93 MiB，没有预设全载门槛。含首次队列状态 P95 1,752.1 ms，慢于 RC2 的 1,628.8 ms。保留旧镜像，本次没有重建或测量 RC3c 容器。|
|历史首收|[RC3b 原验收](RECEIVE50.md)的 IDLE 冷启 Chromium / WebKit P95 分别为 1,314.351 / 1,058.248 ms，两者未过。旧两版共 80 次原页静置均未显示。本次新对照不覆盖原始失败。|
|Mac 原生|未安装此次候选，保留现装旧 RC。|
|Apple Silicon 与 Mac Docker|未做本候选的实机性能或容器验收。|
|Safari、VoiceOver 和缩放|Safari、VoiceOver、实际 200% 缩放均未验。Linux WebKit 不等价于 Safari。|
|Codex MCP 和 Hermes 宿主|无当前用户宿主接入或插件修改。旧夹具和 schema 回归仅限本地合成环境。|
|真实授权与长期 IDLE|未接入飞书或其他租户，未验证真实授权、长连接重连或长期 IDLE。|
|长期能耗|未测真实耗电、硬件唤醒和长时后台成本。|
|PowerShell|未验 Windows 侧安装更新。|
|独立验收|同一集成人复算，未取得独立签字。妙搭为可选项，本次未接入。|

## 固定制品

- 原隔离分支 `codex/6.1.0-coldpath`，工作区 `/workspace/cold`。基线为 [RC3b 证据 8293b391fcbc96d87d1960f5dfb14858393277f3](https://github.com/WJY0413/overseas-marketing-workbench/tree/8293b391fcbc96d87d1960f5dfb14858393277f3)。固定保留 `/workspace/next/fixed-plan` 和 `/workspace/next/plan-fixture`。测试只读取后者的程序文件和解释器，不使用原 profile。
- 本候选 [7000a15e161f81d97206bcac4ead3bba32348328](https://github.com/WJY0413/overseas-marketing-workbench/tree/7000a15e161f81d97206bcac4ead3bba32348328)，独立程序目录 `/workspace/next/live/candidate`，由该提交导出并生成编译缓存。[GitHub 源码 ZIP](https://github.com/WJY0413/overseas-marketing-workbench/archive/7000a15e161f81d97206bcac4ead3bba32348328.zip)本次下载 SHA256 为 `9e800e03b081395949a4257fc323a5544e4fb7f98834c3948d89e6c1be347cce`。GitHub 动态封装可能变化。云端 `/workspace/Workbench-6.1.0-live-7000a15.zip` 为 git archive 封装，SHA256 为 `3dd80512852d9cae304410e35dc7c23256981436c9af16cc27d9275278999a72`。两份候选压缩包去掉顶层路径后内容一致。
- [候选清单](https://github.com/WJY0413/overseas-marketing-workbench/blob/7000a15e161f81d97206bcac4ead3bba32348328/SHA256SUMS.txt)覆盖其余 335 项，自身 SHA256 为 `9da0c5c8d0ff7ada5f82c580ba5910c5d852463a44ef01690fa2f7e9916f25ae`。两版在计时前分别核验 86 和 87 个应用文件。功能试跑与定向单元测试的应用源码与最终候选逐字节对照，未更改。见[候选摘要](results/live/identity.json)与[制品校验](results/live/files.txt)。
- 旧 [RC3b GitHub ZIP](https://github.com/WJY0413/overseas-marketing-workbench/archive/35eefd4921588d851afee4e2290b3b48622b203c.zip) 保留件 SHA256 为 `e718587e083c5745bfabac8db862f9d09fc644b5d5e7b99c7f2f252c34ffc674`。旧 `/workspace/Workbench-6.1.0-plan-35eefd4-linux-amd64.tar` 的 SHA256 为 `a204eeafb0b6ce40af0412a27433501e9687468885fd4d1c1b0a2c7389401d5e`。这些旧制品不包含自动更新改动。
- [项目事件摘要](events.jsonl)不包含完整原生事件流。仅做本地隔离验证，未操作原有服务、真实数据或邮箱，未外发、合并或发布。

## 复算与复现

从本证据提交根目录运行。下列前四条命令仅用清单与原始数据，不启动应用。最后两条需要原云环境中的保留制品。

```sh
sha256sum -c SHA256SUMS.txt
python3 -I benchmarks/live_report.py | cmp - benchmarks/results/live/summary.json
python3 -I benchmarks/live_report.py --csv | cmp - benchmarks/results/live/samples.csv
python3 -I benchmarks/receive50_report.py | cmp - benchmarks/results/receive50/summary.json
(cd /workspace/next/live/candidate && sha256sum -c SHA256SUMS.txt)
python3 -I benchmarks/verify_artifacts.py --plan /workspace/next/github-35eefd4.zip \
  --fixture /workspace/next/plan-fixture --tar /workspace/Workbench-6.1.0-plan-35eefd4-linux-amd64.tar
```

以下为需要独立复现实验时的命令。切勿指向在用配置、客户库或真实账号。每个计时程序单独执行，输出写入新的临时目录。使用原有驱动和本地运行库，其他机器应先满足 Playwright 引擎实际依赖。PowerShell 和桌面客户端无需参与。

```sh
set -eu
umask 077
lab=$(mktemp -d)
mkdir -p "$lab/home/cache" "$lab/home/conf"
export HOME="$lab/home" XDG_CACHE_HOME="$lab/home/cache" XDG_CONFIG_HOME="$lab/home/conf"
export DRY_RUN_EMAIL=true WORKBENCH_DATA_DIR="$lab/data"
export PLAYWRIGHT_BROWSERS_PATH=/workspace/browsers LD_LIBRARY_PATH=/workspace/kit
python -c 'import ctypes; ctypes.CDLL("libGLESv2.so.2")'
export PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS=1
py=/workspace/next/plan-fixture/runtime/bin/python
base=/workspace/next/plan-fixture/program
new=/workspace/next/live/candidate
/workspace/rc/bin/python -m unittest -v scripts.test_inbox_live610 scripts.test_mail610 scripts.test_readpaths610
python benchmarks/live_views.py "$py" "$new" >"$lab/views.jsonl"
python benchmarks/live_receive.py --python "$py" --baseline "$base" --candidate "$new" >"$lab/samples.jsonl"
python benchmarks/live_cost.py --python "$py" --baseline "$base" --candidate "$new" >"$lab/cost.jsonl"
python benchmarks/live_webkit_tree.py --python "$py" --baseline "$base" --candidate "$new" >"$lab/webkit-tree.jsonl"
```
