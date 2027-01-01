# Workbench 6.1.0 RC3c · Linux 原生万封争用补证

**本轮 RC3c 启动至可操作 P95 为 1364.114 ms，20 次都在 1500 ms 内。同期 RC3b 也有 20 次在限值内。** C 的 P50 慢 178.079 ms，P95 快 16.430 ms，只有 8 / 20 个配对更快。没有证据表明 C 稳定提速。保留历史 RC3b 未达线的结果，整体验收仍未完成。仅追加此项证据，没有调整应用、服务或系统配置。

## 本轮与历史数据

[采样设计与机器](results/live-contention/design.json) · [全部原始数据](results/live-contention/contention.json) · [逐次开始和结束](results/live-contention/journal.jsonl) · [驱动输出](results/live-contention/run.txt) · [离线复算](results/live-contention/summary.json) · [历史原始数据](results/plan/contention.json)

每列 n=20，时间单位 ms，P50 / P95 取排序后第 10 / 19 项。各阶段分别从逐次数据计算，不能相加得到总 P95。历史栏只供追溯。

|指标|RC3b 历史|RC3b 同期 B|RC3c 同期 C|
|---|---:|---:|---:|
|创建服务至 /health 就绪|918.522 / 1258.298|382.734 / 886.144|546.727 / 936.085|
|就绪至可操作检查|426.122 / 796.821|378.260 / 560.952|393.530 / 699.798|
|其中导航至 load|215.100 / 522.300|196.500 / 335.300|214.800 / 362.500|
|**创建服务至可操作检查**|**1318.596 / 2066.515**|**827.168 / 1380.544**|**1005.247 / 1364.114**|
|超过 1500 ms|6 / 20|0 / 20|0 / 20|
|服务进程 CPU 时间|910 / 1230|320 / 910|550 / 920|
|压缩进程 CPU 时间|1300 / 1990|810 / 1340|980 / 1350|
|压缩进程 CPU 秒 / 实耗秒|0.945 / 0.998|0.974 / 0.998|0.973 / 1.001|

同期 B 和 C 最大值分别为 1447.096 和 1466.983 ms。每版 20 个有效结果，执行失败 0，删失 0，无补抽、剔除或重试。B 的总时间第 19 项来自第 4 对，启动至就绪 872.410 ms，之后 508.134 ms。C 来自第 11 对，分别为 901.237 和 462.877 ms。相应的导航 load 为 293.700 和 237.900 ms。其余时间还含驱动发起导航、定位与检查往返，不能全归为渲染。CPU 计数器分辨率可导致短窗比值略高于 1。

|检查后采样，MiB，P50 / P95|B|C|
|---|---:|---:|
|服务 RSS|27.047 / 27.055|27.043 / 27.062|
|服务 PSS|23.544 / 23.554|23.544 / 23.562|
|Chromium 进程树 RSS|554.223 / 572.281|559.727 / 572.781|
|Chromium 进程树 PSS|289.671 / 303.455|292.833 / 303.758|

仅前台收件页面检查后的快照。浏览器树为驱动子树中名称含 chrom 的活进程，进程数 P50 / P95 均为 9，排除服务、压缩进程及驱动。RSS 相加可能重复计算共享页，PSS 按比例分摊。没有测后台同步、长期空闲或业务全载，没有新增内存门槛。

## 可比条件和限制

- 固定证据父提交 `7ed6344c98beff1db7258fe38a5c67aff2565857`，分支 `codex/6.1.0-coldpath`。B 为 `35eefd4921588d851afee4e2290b3b48622b203c`，使用 `/workspace/next/plan-fixture/program`。C 为 `7000a15e161f81d97206bcac4ead3bba32348328`，使用 `/workspace/next/live/candidate`。运行前后分别核对 86 和 87 个程序文件的汇总摘要。两版均使用 `/workspace/rc/bin/python`，已有 Jinja 模板缓存分别为 16 和 17 项，计时前按相同方式检查 Python 字节码。
- Debian 13，Linux 6.18.64 x86_64，Xeon Platinum 8573C，可见 5 CPU，配额 4 核及 16 GiB。Python 3.12.14、Playwright 1.62.0、psutil 7.2.2、Chromium 156.0.8078.79。复用[原脚本](contended.py)的双版本模式，奇数对 BC、偶数对 CB，共十个循环。原 [PLAN](PLAN.md) 使用三版本六种顺序，历史 rc3 指 RC3b。本轮 before 指 B，after 指 C。run.txt 每行固定按轮次、B、C 显示整数毫秒，真实执行顺序看 journal 或原始 JSON 的键序。
- 使用相同 [SEED](large_inbox.py) 和生成规则，本轮由双版本模式第一项 B 生成一次，原计划由旧 RC 生成。单账号 sample、10,000 封本地未读合成信头及 10,000 张合成名片。独立临时库首尾摘要一致，为 `75073514bd38d74085d65353815440714d196b95124102aff989a4b1fd955902`。历史数据缺少库摘要，不声称跨轮逐字节一致。
- 同一 Chromium 进程，每次新页面及服务，页面创建和浏览器冷开均在计时外。未清操作系统文件缓存。服务启动后经容器外的 Linux 原生回环 HTTP 检查健康，导航到 /inbox，核对 50 行及“刷新 · sample”可用后停表。随后检查首封和按钮有布局。未点击刷新。关闭 IDLE，应用主动连接被原审计钩子阻断，无真实账号或发信。
- 单个后台进程持续压缩固定 1 MiB 块，zlib 级别 1，原 480 秒保护时限内完成。每次检查压缩 CPU 增量为正。固定压缩任务无法锁定共享宿主每核速度和调度。B 的就绪和总耗时在两轮之间变化明显，不能把跨轮差值记为 C 的收益。
- [采集器](live_contention.py)使用原有 compare 和 trial，在 trial 计时外核对程序与库摘要并记录事件。原始 JSON SHA256 为 `b2c8906c90efe42ad7bf100cec45a8e6d9563bf978cb6508e8dd152c3453e3c7`。日志只覆盖本轮测试，未采集平台完整事件流。压缩进程和临时服务均由原测试夹具退出。

## 固定制品和其余缺口

[原容器证据](LIVE-DOCKER.md)保留。此次只核对既有 tar 摘要，没有构建、加载或运行容器。

|Linux amd64 制品|绝对路径|SHA256|
|---|---|---|
|RC3c wb:live-7000a15|`/workspace/Workbench-6.1.0-live-7000a15-linux-amd64.tar`|`2e2fb29140ab2a31775f8f1910db156d4434af81863f20a2d4028e1b7a3f87af`|
|RC3b wb:plan|`/workspace/Workbench-6.1.0-plan-35eefd4-linux-amd64.tar`|`a204eeafb0b6ce40af0412a27433501e9687468885fd4d1c1b0a2c7389401d5e`|

|事项|边界|
|---|---|
|[原生冷 IDLE](LIVE.md)|Chromium / Linux WebKit P95 1384.311 / 1022.212 ms 均超 1000 ms，本轮未复测|
|Docker CRM|16.723 ms 为首次回环 HTTP P95。WebKit 2507.936 ms 为转发可操作检查单次观察|
|Docker 完整激活|服务 RSS / PSS 中位数 77.31 / 71.06 MiB，无预设门槛|
|新版 macOS 原生|未实装，原现装保留|
|Apple Silicon|待验|
|Mac Docker|待验|
|Safari|待验|
|VoiceOver|待验|
|真实缩放|待验|
|Codex MCP 实际宿主|待验|
|Hermes 实际宿主|待验|
|真实授权 IMAP|待验|
|长期 IDLE|待验|
|长期能耗和硬件唤醒|待验|
|PowerShell|待验|
|独立签字|未取得|
|妙搭|可选，未接真实租户|

## 离线复算

以下命令只读证据，不启动应用、浏览器或负载。[复算脚本](live_contention_report.py)逐条核对顺序、原始值、摘要、计数、分位及历史失败。原采集命令记录在 design.json，既有记录无需重新采样。

```sh
cd /workspace/cold
sha256sum -c SHA256SUMS.txt
python benchmarks/live_contention_report.py | cmp - benchmarks/results/live-contention/summary.json
```
