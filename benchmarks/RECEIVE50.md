# Workbench 6.1.0 RC3b · 首收 50 封浏览器续验

**保留 RC3b，整体未通过。** 仅补验收证据。Linux 原生回环合成测试共 320 次，无重试和剔除。按触发方式分开判定 1 秒目标。

- **前台手动刷新通过。** 两个浏览器中 RC3b 各 20 次均在 1 秒内看到 50 封。P95 分别比同期 RC2 高 40.201 和 42.498 ms，不能据此声称新版收件更快。
- **IDLE 启动首收未过。** 从创建进程到首次查看，RC3b 的 Chromium 为 8 / 20 次在 1 秒内可见，WebKit 为 17 / 20。WebKit 同期 RC2 达线而 RC3b 未达线。第 19 顺位的 Chromium 样本 #245 在 989.596 ms 开始导航，随后 324.755 ms 到可见。WebKit 样本 #268 则分别为 523.740 和 534.508 ms。两版在 Chromium 组的导航前服务时间都较长，不能从这组数据将差异归因于浏览器绘制。
- **推送后由驱动立即重看通过，原页自动可见未过。** 两版共 80 次原页观察中，全部在 313.560 ms 内重新进入 IDLE，但直到至少 1,003.177 ms 观察时，原页仍为零行。后续单独访问全部显示 50 行。不能将后台收到、原页重开和自动可见混为一个时延。原页自动可见的 P50 / P95 没有可报告的有限值。
- **原有两项缺口保留。** 万封争用 Web 冷启 P95 2,066.515 ms，目标 1,500 ms。Docker 常规浏览经首次计划再到队列状态的合计 P95 为 1,752.122 ms，慢于 RC2。以下只复算固定旧样本，不替换原结论。

[全样本 JSONL](results/receive50/samples.jsonl) · [全样本 CSV](results/receive50/samples.csv) · [汇总 JSON](results/receive50/summary.json) · [测试程序](receive50.py) · [复算程序](receive50_report.py) · [原 RC3b 验收](PLAN.md)

全样本 JSONL SHA256 为 `f09141f22e8f89f6c5d990306b099243ded9adeaf027a893a8b98cf26f70f1c2`。CSV 为便于逐条比较的计时列，页面内容核验、命令类型与环境信息见 JSONL。项目[事件记录](events.jsonl)只包含必要的执行摘要，未取得完整平台事件流。

## 首收结果

同一浏览器、同一触发方式下相邻比较。每格每版 20 次，时间为 P50 / P95 毫秒。截止 1,000 ms 的计数按每次实测单独计算。

|浏览器|触发方式|RC2|RC2 ≤1 秒|RC3b|RC3b ≤1 秒|RC3b 判定|
|---|---|---:|---:|---:|---:|---|
|Chromium|手动刷新|446.616 / 595.639|20 / 20|467.786 / 635.840|20 / 20|通过|
|WebKit|手动刷新|483.917 / 559.582|20 / 20|453.698 / 602.080|20 / 20|通过|
|Chromium|IDLE 启动首收|1,050.660 / 1,380.312|7 / 20|1,182.536 / 1,314.351|8 / 20|未通过|
|WebKit|IDLE 启动首收|845.690 / 982.069|20 / 20|848.314 / 1,058.248|17 / 20|未通过|
|Chromium|IDLE 推送后立即重看|406.879 / 487.227|20 / 20|418.929 / 592.693|20 / 20|通过|
|WebKit|IDLE 推送后立即重看|379.255 / 442.051|20 / 20|381.138 / 454.547|20 / 20|通过|
|Chromium|IDLE 原页静置|未观察到|0 / 20|未观察到|0 / 20|未显示|
|WebKit|IDLE 原页静置|未观察到|0 / 20|未观察到|0 / 20|未显示|

### 对照差值

仅在有可见时间的格子计算。先按轮次相减，再取 20 个配对差中间两项的算术平均。差为负表示 RC3b 更快。由于宿主调度变化与小样本，不能把差值直接归因于版本。

|浏览器|触发方式|RC3b 减 RC2 配对差中位数，ms|RC3b 更快|
|---|---|---:|---:|
|Chromium|手动刷新|+15.312|8 / 20|
|WebKit|手动刷新|-48.453|13 / 20|
|Chromium|IDLE 启动首收|-19.570|11 / 20|
|WebKit|IDLE 启动首收|+29.190|8 / 20|
|Chromium|IDLE 推送后立即重看|+37.601|7 / 20|
|WebKit|IDLE 推送后立即重看|-6.189|11 / 20|

### 前后台分段

按每条记录取差，再分别求 P50 / P95，单位为 ms。不能将不同阶段的 P95 相加。IDLE 冷启动下，驱动要等服务就绪和协议两个条件均满足。推送后立即重看的计时包含测试服务器发出事件前设为 10 ms 的事件检查间隔及应用自身的合并等待。

|触发方式与分段|Chromium RC2|Chromium RC3b|WebKit RC2|WebKit RC3b|
|---|---:|---:|---:|---:|
|IDLE 启动首收，启动到健康检查|730.321 / 932.094|724.107 / 847.660|373.955 / 512.654|376.644 / 548.800|
|IDLE 启动首收，启动到首次进入 IDLE|793.013 / 1,003.573|832.056 / 990.848|462.868 / 611.982|477.314 / 655.879|
|IDLE 启动首收，首次导航到可见|340.618 / 466.417|350.540 / 470.193|360.591 / 558.819|390.425 / 484.610|
|IDLE 推送后立即重看，推送到重新进入 IDLE|204.079 / 250.081|227.683 / 263.609|208.845 / 237.226|211.234 / 255.194|
|IDLE 推送后立即重看，立即重看到可见|192.786 / 254.292|185.655 / 287.960|180.421 / 222.485|168.038 / 223.564|
|IDLE 原页静置，推送到重新进入 IDLE|195.880 / 266.187|224.282 / 293.113|212.360 / 242.749|219.261 / 243.682|
|IDLE 原页静置，推送到原页观察截止|1,006.073 / 1,011.692|1,005.012 / 1,010.604|1,007.690 / 1,027.261|1,006.168 / 1,010.707|
|IDLE 原页静置，截止后独立访问到可见|168.272 / 192.851|155.569 / 206.708|157.250 / 252.525|152.307 / 204.116|

## 试验设计与可见口径

[冻结设计](results/receive50/design.json) 的 SHA256 为 `657d39ee1b6d5143d8b95109fbf3aa63543644a14c38ba3f470833ed36fde100`。先固定样本、顺序和终点，运行器在首行写入设计、程序目录、解释器与脚本摘要。原生 Linux 上两版使用同一个 RC3b Python 3.12.14、相同驱动、相同夹具。每一条都用新应用进程、新临时 HOME、新本地库、新回环 IMAP 端点、新浏览器上下文。保留系统文件缓存、编译模板与两个无头浏览器进程，未在样本间清缓存。由同一集成人执行与复核。

- 同一台 Debian 13 Linux 6.18.64 x86_64 云主机，Xeon Platinum 8573C，cgroup 配额 4 核和 16 GiB。驱动 Python 3.12.14、Playwright 1.62.0，Chromium 156.0.8078.79 与 Linux WebKit 26.5，1280 × 800 CSS 像素。没有另加压缩负载，宿主调度不可控。
- 两个浏览器各 4 种触发方式，每格做 20 对。每轮按浏览器和方式列举 8 格，再按从零开始的轮号循环左移。每格相邻串行执行两版，偶数轮 RC2 在先，奇数轮 RC3b 在先，每个格子 10 次 AB 和 10 次 BA。每版每格 20 次，合计 320 次独立进程。没有删除慢样本、跨格合并或重复抽样。最近秩 P50/P95 分别为从小到大第 10、19 个。门槛按未进一步取整的记录计算，P95 ≤ 1,000 ms。每格仅 20 次，单个慢样本可能不改变 P95。
- [原有假 IMAP](mail_flow.py)使用进程内测试连接适配器。测试应用只允许连接指定的本机回环端点，演练模式开启。一个合成账户、UIDVALIDITY 90、UID 1 至 50、相同发件人和主题序列，50 条未读。无上游服务、真实 TLS、授权或额外网络延迟。应用启动时测试夹具为替换连接器先导入收件模块，这一点与日常启动存在差别。只取信头和必要的标记，不取正文和附件。
- 实际检查 50 行主题逐项按 UID 倒序匹配、50 个未读标记、每行有布局、首行主题进入可见视口，跨两帧后再次检查。50 行列表需要滚动。终点包含浏览器驱动和断言往返，不等于显示器像素出现的精确时刻。历史 RC2 的 677 / 685 ms 各为单次且终点只检查页面内容，不与此处样本混算。

|方式|起点与终点|可回答的问题|
|---|---|---|
|手动刷新|首次打开空列表，服务器已有 50 封。调用真实「刷新 · sample」按钮至新列表可见。此前未连接过 IMAP。|前台已开，首次点击需等待多久。服务启动、首个空页和浏览器启动不计入。|
|IDLE 启动首收|服务器已有 50 封。从创建应用进程计时，健康检查成功且假服务器看到首轮 IDLE 后，驱动立即首次打开收件箱并核验。|冷服务启动至首次查看。包含后台初始同步和前台导航。浏览器引擎、上下文和空标签已建立。|
|IDLE 推送后立即重看|空服务已连 IDLE，浏览器已打开空列表。发布 50 封并触发 EXISTS，假服务器看到同步后重新进入 IDLE 就由驱动立即重新访问收件箱。|从发布到辅助重看的可见时间。驱动知道协议事件，省略用户等待和反应时间。这个场景需要导航。|
|IDLE 原页静置|同样发布 50 封，原页不点击、不导航，至少等 1,000 ms 再读原页面。记录观察时间、原页行数、重新进入 IDLE 时间，最后单独做一次访问确认。|能否在原页自动看到新信。原页仍空则可见时间右删失，只知道截至观察点没有看到信。后续访问不计入自动显示，不能用 1,000 ms 填补分位数。|

[收件页](../app/templates/inbox.html) 明示重新查看列表可显示新邮件。[后台监听](../app/services/idle.py)负责更新本地索引。[页面脚本](../app/templates/_mail.html)在导航时换入列表。收到 EXISTS、重新进入 IDLE、原页自动变化和重新访问后的浏览器可见是四个独立事件。原始数据的 first_idle_ms 从进程创建开始，rearmed_ms 从推送开始，均为假服务器的协议观察时间。后者包括同步、标记核对及协议往返，未测 SQLite 提交瞬间。静置组的 layout 记录后续确认访问，原页见 passive 字段。

## 既有万封争用与 Docker 对照

### 从既有 20 轮逐条复算，未重跑

[原始万封记录](results/plan/contention.json)和[原采集脚本](contended.py)的第三列 rc3 为 RC3b。Linux 原生、合成万封和万张名片、同一 Chromium 进程，各次新页面与新服务。持续压缩固定数据，后台同步关闭。健康检查通过后导航至收件箱，检查 50 行和刷新按钮可用。后续布局抽查不在结束时刻内。下列时间为 ms，分别列 P50 / P95。

|阶段|RC2|RC3b|
|---|---:|---:|
|创建服务至健康检查成功|921.858 / 1,359.101|918.522 / 1,258.298|
|请求至首字节|24.7 / 50.0|24.0 / 41.3|
|导航起点至响应结束|39.7 / 67.0|39.7 / 54.0|
|导航起点至 DOMContentLoaded 完成|240.1 / 467.7|199.4 / 513.6|
|导航起点至 load 完成|326.2 / 470.1|215.1 / 522.3|
|就绪后除导航的剩余时间|239.066 / 336.335|214.906 / 307.562|
|就绪至可操作检查结束|571.723 / 734.457|426.122 / 796.821|
|启动至可操作检查结束|1,459.614 / 1,994.721|1,318.596 / **2,066.515**|
|超过 1,500 ms|8 / 20|6 / 20|

每条记录按 checked 减 ready 得到就绪后总时间，再减去 navigation[3] 得到剩余时间。该差值包含开始导航前的驱动工作、加载完成至实际按钮检查、进程通信及计时分辨率，无法从原记录单独识别按钮检查的耗时。导航子项包含重叠阶段，各列分位数不能相加。RC3b 的第 19 顺位对应原始第 1 轮，该次 1,252.169 ms 就绪，加 522.300 ms 导航和 292.046 ms 其余工作，共 2,066.515 ms。已知 1,500 ms 目标继续未过。

RC3b 首屏检查后服务进程中位 RSS / PSS 为 27.043 / 23.942 MiB，浏览器进程树为 565.660 / 296.633 MiB。浏览器树 RSS 可能重复计入共享内存，PSS 按比例分配。未含驱动及压缩进程，未测浏览器自身冷开。这些是早先争用测试中的瞬时取样。

### 保留原 Docker 同机证据

[原始逐次 HTTP](results/plan/catalog.jsonl)及[原报告](PLAN.md)中常规顺序每版 6 个新服务进程。Linux amd64 容器已启动，使用相同已初始化合成库和关闭后台同步的配置。HTTP 计至完整响应，无浏览器可操作时间。组合按每轮先求和再取分位数，P95 为样本最大值。RSS / PSS 为服务进程中位数。

|阶段|RC2|RC3b|
|---|---:|---:|
|首次 CRM 回环 HTTP P95|18.504 ms|17.989 ms|
|八页首读之和 P95|1,501.4 ms|203.0 ms|
|八页后 RSS / PSS|76.32 / 70.04 MiB|36.16 / 29.86 MiB|
|八页加首次运行计划 P95|1,618.5 ms|1,236.7 ms|
|再计首次队列状态 P95|1,628.8 ms|**1,752.1 ms**|
|再计服务启动 P95|2,044.2 ms|2,141.8 ms|
|完整业务核心激活后 RSS / PSS|82.21 / 75.94 MiB|77.16 / 70.93 MiB|

只读浏览阶段有改善。计入首次队列状态后，RC3b 比 RC2 增加约 123.3 ms，仅 2 / 6 对更快。完整激活表示计划已运行且调度核心被加载，不覆盖全部可选导入和附件处理，没有新设 RSS 门槛。两版激活后各一次 12 秒服务 CPU 增量为 0 ms，不能据此推断长期能耗或 IDLE 开启时的成本。

## 版本、验收范围与可复核路径

- 仅在 `codex/6.1.0-coldpath` 添加验收脚本与证据。保留 [03:47 固定证据 bfcc0b5699e9efd3ab53a1788e574fbe9b2df3a6](https://github.com/WJY0413/overseas-marketing-workbench/tree/bfcc0b5699e9efd3ab53a1788e574fbe9b2df3a6)。未更改应用、模板、数据库、运行时及恢复授权逻辑。未操作 Mac、既有服务、生产库或真实账号，未发送真实邮件，未发布。
- RC2 应用 [cbd50b2a4973de09966a77ff020f5ba5a29e1bf4](https://github.com/WJY0413/overseas-marketing-workbench/tree/cbd50b2a4973de09966a77ff020f5ba5a29e1bf4)，[安装制品依据](results/checkpoint/identity.json)为 7bc17bd15709fff14089ede4d91dc41891b0c588，已核对 `/workspace/night/native-fixture/program` 的 82 项。
- RC3b 应用 [35eefd4921588d851afee4e2290b3b48622b203c](https://github.com/WJY0413/overseas-marketing-workbench/tree/35eefd4921588d851afee4e2290b3b48622b203c)，固定源码 `/workspace/next/fixed-plan`，安装目录 `/workspace/next/plan-fixture`。已核对 308 项源码清单、共同程序 86 项、两个入口与三个暂存插件文件。[GitHub ZIP](https://github.com/WJY0413/overseas-marketing-workbench/archive/35eefd4921588d851afee4e2290b3b48622b203c.zip) 保留下载件的 SHA256 为 `e718587e083c5745bfabac8db862f9d09fc644b5d5e7b99c7f2f252c34ffc674`。动态封装今后可能有变化。[固定清单](https://github.com/WJY0413/overseas-marketing-workbench/blob/35eefd4921588d851afee4e2290b3b48622b203c/SHA256SUMS.txt) 自身 SHA256 为 `f539aa0540b18a62bb27bed7a51f215831a48342f4a84bfa5951cb6fc29ddcf4`。
- [原生及镜像身份](results/plan/identity.json) 和[本轮校验](results/receive50/files.txt)覆盖 Linux amd64 镜像 `sha256:2b8574faa4cb6cc83d115b16afd8ae86dd2af6da3c00b077b43c03630763693b`，11 层全部复核，未重建或启动。原环境 `/workspace/Workbench-6.1.0-plan-35eefd4-linux-amd64.tar` 的 SHA256 为 `a204eeafb0b6ce40af0412a27433501e9687468885fd4d1c1b0a2c7389401d5e`。没有上传镜像。
- [原 Linux 回归](results/plan/tests.txt)仍为 323 通过、1 项因缺 PowerShell 跳过，包括本地假 SMTP 丢最终响应重放、合成 IMAP 换代、通讯录来源隔离、MCP schema 和 Hermes 注册夹具。没有把本轮的只收信头测量算成再次验过全部业务。
- 仍未验证 RC3b 的 macOS 原生安装、Apple Silicon 性能与 Mac Docker、Safari、VoiceOver 和实际 200% 缩放、用户宿主中的 Codex MCP 与 Hermes、长期能耗和硬件唤醒、真实租户 IMAP 授权与长期 IDLE、PowerShell 安装更新和独立签字。现装旧 Mac RC 不能代替新版验收。SMTP 授权不证明 IMAP 或 IDLE 可用。妙搭可选。

## 复算

从此证据快照根目录运行。标准库离线复算 [全部原始样本](results/receive50/samples.jsonl)和[旧记录摘要](results/plan/summary.json)，不会启动应用、浏览器或镜像。CSV 空白可见时间表示静置组未观察到显示。第 1 行 JSON 为元数据，后续按实际执行顺序保存。运行器摘要与冻结设计均由复算脚本核对，任何缺项、次序错位、未实际显示 50 行的确认访问、正文或附件读取都会令校验失败。

```sh
set -eu
sha256sum -c SHA256SUMS.txt
python3 -I benchmarks/receive50_report.py | cmp - benchmarks/results/receive50/summary.json
python3 -I benchmarks/receive50_report.py --csv | cmp - benchmarks/results/receive50/samples.csv
python3 -I benchmarks/receive50_report.py --historical
python3 -I benchmarks/catalog_report.py --plan | cmp - benchmarks/results/plan/summary.json
```

原环境制品验证如下。若在其他环境，仅持有源码也可完成上方的离线复算。

```sh
(cd /workspace/next/fixed-plan && sha256sum -c SHA256SUMS.txt)
python3 -I benchmarks/verify_artifacts.py /workspace/Workbench-6.1.0-coldpath-7bc17bd.zip \
  --fixture /workspace/night/native-fixture
python3 -I benchmarks/verify_artifacts.py --plan /workspace/next/github-35eefd4.zip \
  --fixture /workspace/next/plan-fixture --tar /workspace/Workbench-6.1.0-plan-35eefd4-linux-amd64.tar
```

### 仅供复现实验

独立重测只使用已核对的测试程序目录，不运行带原 profile 的启动器。服务子进程只继承可执行路径和合成参数。没有改动现装或全局配置。初次空页预检时 Playwright 的主机库探测未识别 `libGLESv2.so.2`。已确认原环境的 `/workspace/kit` 能加载该库，并沿用上轮进程级 Playwright 设置，实际启动 WebKit 26.5。保留[运行输出](results/receive50/driver.txt)。此设置仅适合该实例的已有本地库，其他机器应先准备本机依赖。

```sh
set -eu
umask 077
lab=$(mktemp -d)
mkdir -p "$lab/home/cache" "$lab/home/conf"
export HOME="$lab/home" XDG_CACHE_HOME="$lab/home/cache" XDG_CONFIG_HOME="$lab/home/conf"
export PLAYWRIGHT_BROWSERS_PATH=/workspace/browsers LD_LIBRARY_PATH=/workspace/kit
python -c 'import ctypes; ctypes.CDLL("libGLESv2.so.2")'
PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS=1 python benchmarks/receive50.py \
  --python /workspace/next/plan-fixture/runtime/bin/python \
  --rc2 /workspace/night/native-fixture/program \
  --rc3b /workspace/next/plan-fixture/program >"$lab/receipt.jsonl" 2>"$lab/run.log"
python -I benchmarks/receive50_report.py --data "$lab/receipt.jsonl"
```
