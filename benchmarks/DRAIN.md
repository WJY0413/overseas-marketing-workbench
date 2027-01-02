# 6.3.0 任务结束后五分钟的内存与响应

**决策**　保留 [6.3.0](https://github.com/WJY0413/overseas-marketing-workbench/tree/1e5b2722f9f9fdbec0b9d9096f9fcc9e8361b59a) 的运行逻辑。[隔离实验 452ab4415d5f0fa95ceabdd122e4efb6d3e3c7f6](https://github.com/WJY0413/overseas-marketing-workbench/tree/452ab4415d5f0fa95ceabdd122e4efb6d3e3c7f6) 对 19 种表模型延后构建 Pydantic 校验与序列化结构。实测 300 秒 RSS 平均少 0.35 MiB，约 0.44%，第二对反向。完整操作的两种顺序 P95 都有回退。没有稳定证据支持替换，分支末端撤回模型改动，保留实验提交、夹具与记录。没有更改发布、用户机器、外发权限和任何实际账号。

[复算结果](results/drain/summary.txt) · [启动与 API 原始记录](results/drain/pages.jsonl) · [千封 A1](results/drain/A/run01/events.jsonl) · [B2](results/drain/B/run02/events.jsonl) · [B3](results/drain/B/run03/events.jsonl) · [A4](results/drain/A/run04/events.jsonl)

## 谁还持有内存

|对象|生存期及测量依据|
|---|---|
|原生壳与会话|AppKit 管理 WKWebView、私有管道和窗口。后台继续会保留页面和未提交表单。明确退出断开管道。工具单独唤醒的只读服务空闲 6 秒退出，附着窗口后会转为交互所有者。此次只测 Linux 中的子进程，未计入 Apple 或浏览器开销。|
|业务核心|[entry.Core](../app/entry.py) 首次加载后保留 app.main、路由、依赖与模型。已审批、待发、状态未知、未完成交接、非默认同步或规则配置可能要求启动时即恢复。只读轻页面不绕过恢复门。把 Core.app 设空无法卸载 Python 模块、ORM 注册表、回调或活跃请求。|
|调度和队列|[main.startup](../app/main.py) 取得数据库的 dispatch.lock 后才允许恢复及调度。队列为数据库中的持久行，逐封提交前写意图，未确认的接受结果须核实。调度器按提交事件与截止时间唤醒，等待中的任务、暂停、交接和退信/跟进维护不能随意移除。退出时先等待调度工作收尾再释放文件锁。|
|SQLite 与缓存|[调度器](../app/scheduler.py) 在活跃批次变为无下一截止时尝试回收。文件池无借出连接时 dispose，再 GC 和平台支持的分配器回收。暂停或演练也可能使 delay 为空，单次查询为空不证明可退出。保留引擎的编译缓存。图片字节在 SQLite 按摘要共享，内存只展开当前提交。审批及附件摘要缓存在批次或分块内，不跨交接复用。|
|收件与通讯录|[Watcher](../app/services/idle.py) 持有独立的单账号 IDLE 会话、唤醒管道和索引变更通知。收件及通讯录使用[短 SQLite 事务](../app/mail_store.py)，独立于 ORM 连接池。交互进程关闭才停止 watcher。不能为了卸载业务模块让同步断档。|

在同一构建的独立空目录里分段导入，[A 单次](results/drain/A/owner.jsonl) RSS 依次为解释器 9.88、入口与目录 24.13、FastAPI 36.88、SQLAlchemy 48.26、SQLModel 53.73、表模型 57.52、业务入口 62.09、启动完成 66.03 MiB。关调度、验证可重新获取文件锁且不退出解释器后仍为 66.04 MiB。数值按导入顺序累计，含共用依赖，不能视作各库的独占占用或物理下界。[B](results/drain/B/owner.jsonl) 启动时 19 份校验结构均未构建，显式调用后全部生效。两版 SQLite DDL、模型 JSON Schema 摘要相同，缺必填字段仍被拒绝。延迟初始化未消除 ORM 与框架。

[20 封诊断](results/drain/A/cache.txt) 在实际隔离提交后，现有策略使池中两个空闲连接归零，RSS 从 77,044 降到 73,348 KiB。立即再回收为 73,364 KiB，再清 46 条编译 SQL 并回收为 73,192 KiB。仅多出约 0.17 MiB，后续还要重新编译。未在产品启用。关闭额外调试范围信息的[独立探针](results/drain/A/no-debug-ranges.txt)也未显示数量级变化，保留异常定位。探针访问的引擎私有计数仅用于诊断。

## 同机批处理与长期驻留

Linux 6.18.64 x86_64，4 核配额，16 GiB，Python 3.12.14。沿用合成快照 SHA256 `0e400e742c28837cbaace4277ecad6dff6c5e02cbe4fd859846460e9448f3d5e`，每次独立临时目录。7,803 家虚构公司、14,363 条历史草稿、13,689 条活动及 128,682 条事件。A 是发布源码 1e5b272，B 基于证据 a66d77c，产品差异仅 app/models.py。Linux 资源包均显示 630.1，按源码摘要识别，未将实验版作为安装包交付。

单个前台服务无浏览器，模拟一个后台收件账号。四邮箱轮流发给 1,000 个不同模拟对象，独立开头、97 词、一张相同的 77,759 字节 PNG。模拟时间加速排期，真实单调时钟计时。服务强制走已激活的完整业务路径。采用 app.entry、真实队列与持久化、进程内 SMTP 替身、回环假 IMAP、假 MX，禁止外部连接。每轮分别解析 1,000 份 MIME 校验内容、顺序、时段、间隔、额度、图片、数据库完整性。四轮均每个账号 250，未见重复、遗漏、外发或错图。[四份](results/drain/A/run01/audit.json) [逐轮](results/drain/B/run02/audit.json) [审计](results/drain/B/run03/audit.json) [结果](results/drain/A/run04/audit.json)。

预定 ABBA，前一轮 10 秒样本后才可启动下一轮。活跃批次互不重叠，静置与其他进程可重叠。首对有短时诊断，后两轮覆盖同机其他试次的静置结束和离线审计。内核共享页分摊随进程数变化，尤其影响 PSS。两版都未另起批处理进程。驱动、协议替身服务器及独立事后审计不计入服务，进程内 MIME 写入替身计入。每版 2 次，表中为均值，不计算两次试验的 P95。

|服务指标|A 原版|B 实验|
|---|---:|---:|
|启动后空闲 5 秒 RSS / PSS MiB|73.14 / 68.69|73.19 / 66.79|
|启动后空闲 5 秒 CPU 核秒|0.02|0.01|
|含计划至完成 CPU 核秒|97.38|87.59|
|同阶段墙钟秒|154.89|144.82|
|峰值 RSS / 采样峰值 PSS MiB|89.27 / 83.31|89.01 / 82.15|
|完成后 10 秒 RSS / PSS MiB|78.84 / 72.87|78.45 / 71.56|
|完成后 60 秒 RSS / PSS MiB|78.84 / 71.37|78.45 / 69.76|
|完成后 300 秒 RSS / PSS MiB|78.80 / 72.33|78.45 / 69.50|
|完成后 10 / 60 / 300 秒累计 CPU 核秒|0.055 / 0.215 / 0.990|0.035 / 0.165 / 0.820|
|300 秒 RSS 比就绪后多出 MiB|5.66|5.27|

峰值 RSS 取进程 VmHWM 和所有直接观测的最大值，PSS 仅为分段快照。最后一条活动持久化后，夹具可能在引擎回收之前或之后观察完成，不能用单个 finished 样本判断尾部驻留。最终 RSS 四次为 79.16、78.13、78.77、78.44 MiB。B 比 A 分别低 1.03 和高 0.33 MiB。CPU 的均值差不能直接归因于模型优化，批处理开始时已完成启动，外部负载和计时影响未被排除。300 秒后首次进度读取分别为 48.53、25.56、7.18、77.96 ms。

千封夹具沿用原先的 uvicorn.run，包含约每秒十次状态检查，不能把该 CPU 数值当成原生空闲功耗。四轮结束后未退出、未重启服务，保留原会话静置 300 秒，复读进度后触发回环 IDLE，50 封头在 157、135、179、219 ms 内写入索引。每轮只用一个连接。此项只测入库，无浏览器可见计时。

## 两种顺序的首次访问

原生子进程启动后使用私有管道握手及一次性凭证访问收件箱，确认完整核心未激活。各轮使用同一个合成快照的新临时副本。顺序 ABBABAAB 重复 5 次，每次交替测试两种路径，每版本每顺序 20 个新进程。仅统计经过认证的本地 HTTP 请求，排除启动、浏览器和检查状态请求。两页及完整累计均先按同一次试验加总，再取近秩 P95（第 19 个），包含所有慢样本。第三项为 /api/sync/bd-database/status，确认会激活完整核心。两页热访问与首次响应正文摘要一致。

|访问顺序|版本|两页 P50 / P95 ms|含完整激活 P50 / P95 ms|
|---|---|---:|---:|
|规则 → 合规|A|30.62 / 39.11|1208.68 / 1496.85|
|规则 → 合规|B|30.42 / 39.01|1211.54 / 1707.63|
|合规 → 规则|A|29.85 / 61.35|1297.36 / 1891.09|
|合规 → 规则|B|30.81 / 53.77|1205.97 / 2205.42|

两个顺序的完整累计 P95 分别增加约 211 和 314 ms。样本不足以归因或许诺跨硬件表现，未证明尾延迟无损。

## 复现和安全约束

在仓库证据提交运行下列第一条命令。需要本项目原有的 Python 3.12 与 psutil。复算不连接邮箱，不读业务库。样本保存在 benchmarks/results/drain。本轮目录为 /workspace/cold 和 /workspace/drain。数据包、原始邮件、配置和密钥不入库。

```sh
python -B benchmarks/drain/recompute.py
sha256sum --check --quiet SHA256SUMS.txt
```

重做实验需为 A、B 各自准备源码提交及锁定的 Python 3.12 构建环境，用各自 scripts/build_native.py --host-python --resources-only --output 生成独立资源包，路径为 $lab/A/payload 和 $lab/B/payload。不要启动实验版接管用户资料。本轮复用已核对的 /workspace/v624/release4 及 /workspace/v624/A/seed，B 为 /workspace/drain/B/payload。两个程序目录全部 .py 比对仅 models.py 有差异。先用 [630 合成夹具](630.md) 生成或复用同一 seed。冻结数据仅用于本机复验，含生成时间和随机值，重新生成的数据库哈希可不同。页面脚本默认只接受上述已验证快照。异机新快照需单独核实和记录摘要，不能混入本轮样本。

在新的隔离实验根下，lab、driver、repo、py 使用绝对路径。driver 是证据仓库的 benchmarks/campaign，py 是带 psutil 的驱动解释器。每个子目录只能使用一次。依次启动 A/run01、B/run02、B/run03、A/run04，每次至少等前一轮写入 idle10 再启动下一轮。各自的 run 目录内执行下面三条夹具命令。实验会等待 300 秒，之后才做首次复读和 50 封回环收信检查。

```sh
umask 077
"$py" -B "$driver/trial.py" --cost --headless-core --residency
"$py" -B "$driver/audit.py"
"$py" -B "$driver/cost.py" events.jsonl >summary.json
```

所有收件/发送账号均为本地模拟，原生检查通过临时私有启动管道和受保护回环端口发起。页面测试在 A4 的 idle10 后开始。再次打开资料用的是已审计且进程退出、只在实验目录中的原数据文件。不能对个人安装或任何生产资料运行这些脚本。每次打开写入新的夹具标记，已有标记会拒绝覆盖。两个 20 封诊断另用临时 seed 副本和独立 wire 目录，在与 [serve.py](campaign/serve.py) 相同的隔离 HOME、WORKBENCH_DATA_DIR 和空环境中运行。

```sh
"$py" -B "$repo/benchmarks/drain/pages.py" "$lab"
"$py" -I -S -B "$repo/benchmarks/drain/ownership.py" "$lab/A/payload"
"$py" -I -S -B "$repo/benchmarks/drain/ownership.py" "$lab/B/payload"
"$py" -B "$repo/benchmarks/drain/reopen.py" "$lab/B/run03"
"$py" -B "$repo/benchmarks/drain/reopen.py" "$lab/A/run04"
# 两次小样本诊断各自使用全新工作目录，data/workbench.db 为合成副本
env -i HOME="$PWD" WORKBENCH_DATA_DIR="$PWD/data" PATH=/usr/bin:/bin DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false "$py" -I -S -B "$repo/benchmarks/drain/profile.py"
```

回归使用 B 的源码和已构建的常规资源包，另构建隔离包。清空继承环境，HOME、TMPDIR、WORKBENCH_DATA_DIR 都指向新实验目录，保留 Node 和测试依赖，DRY_RUN_EMAIL=true、BOUNCE_SCAN_ENABLED=false。WB_TEST_RELEASE_PAYLOAD 为 B 常规包。WB_TEST_NATIVE_PAYLOAD 和 WB_TEST_ISOLATED_PAYLOAD 仅指 B 的 --isolated-check 包。运行 python -B -m unittest discover -s scripts -p 'test_*.py' -v。无生产外发或授权操作。

## 复核、退出与决定

[回归日志](results/drain/regression.txt) 记录实验版 372 项，371 通过、0 失败，历史 Windows 安装器需 PowerShell 的 1 项跳过，264.805 秒，退出码 0。包括队列所有者互斥、后台继续、借出连接保护、暂停及排期持久化、发送中断恢复、最终 SMTP 确认丢失进入未知状态且不自动重发、既有收信和工具接口。只做隔离模拟，未对外发送。

第一次原生重开探针使用 [9751adb](https://github.com/WJY0413/overseas-marketing-workbench/blob/9751adbedc0158d8df1ed26a0f8e86c98985eb51/benchmarks/drain/reopen.py#L93)。[A1](results/drain/A/initial-reopen.jsonl) 和 [B2](results/drain/B/initial-reopen.jsonl) 均已记录 300 秒，查询看见第 51 条后在第 93 行断言失败，退出码 1。该断言错误地把已有 50 条记录的恢复当作空库首次收件，只接受一次 headers。最初未记录失败时的命令列表，不把这两次计为通过。检查 sync_selected 发现已有高水位时还会同步上一页 FLAGS。修正夹具后使用剩余两份已审计资料，记录首次 FLAGS、一次信头增量及后续 FLAGS，要求单一会话、无正文或附件请求、发送尝试总数不增加，最后关闭私有控制管道并等待进程退出。未重抽四轮任务或 80 次页面计时。早期空库诊断按表名反射多计基类，已改用实际映射对象并验证 19 张表。

修正后的 [A4](results/drain/A/checked.jsonl) 与 [B3](results/drain/B/checked.jsonl) 原生子进程均正常退出。对同份任务库的再打开与连续驻留分开报告。恢复后 RSS 分别 31.01 和 30.99 MiB，明确访问同步状态后变为 71.23 和 71.20 MiB。此后 300 秒分别为 70.94 和 71.14 MiB，累计 CPU 增量按 10 ms 精度为 0 和 0.01 核秒。后台第 51 条入库 231 和 210 ms，单会话、发送尝试维持各 1,000、无新增外发。此处服务为真实 native_host 的私有握手与事件循环，传输使用本机 IMAP 替身，未启动 Swift 窗口。该结果支持保留事件驱动入口。主动退出再开有重新初始化与授权成本，不能计作任务自动回收。

[撤回提交 ec77d25fd65a445f064fdf91bd2f415629edd1a0](https://github.com/WJY0413/overseas-marketing-workbench/commit/ec77d25fd65a445f064fdf91bd2f415629edd1a0) 恢复原表模型。对照 v6.3.0，分支末端 app、macos、scripts、plugins、VERSION、桌面和 MCP 入口无差异。未将任何测量代码接入产品。

剩余缺口为完整激活后的常驻核心、首次业务激活尾延迟、批处理峰值及稳定可重复的 CPU 降幅。空库导入轨迹已接近 66 MiB，清空 SQL 缓存不能解决主要开销。先前独立空资料宿主 26 MiB 的实验无法继承同一工作区。将核心改成独立进程需要在进程边界重新验证数据库锁、在途写入、授权、计划任务、未知接受结果、异常退出及窗口和 IDLE 所有权。没有这组证据不启用自动重启或拆分。真实 Mac 的 physical footprint、用户实际宿主、跨平台长期能耗、真实 IMAP 授权、跨 25 分钟续订及真实网络送达没有在本轮测量。不得把无窗口的服务 RSS/PSS 或 5 分钟 CPU 当整机数据。
