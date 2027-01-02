# Workbench 6.1.0 RC3c · 固定源码 Linux 合成全量回归

**发现 327 项，326 通过，0 失败，0 错误，1 跳过。退出码为 0。** 一次执行原项目全量发现命令，没有筛选、重试、增加或改写测试。唯一跳过项需要 PowerShell。原版 324 项记录、定向测试、Docker 最小回归和性能样本均未计入本次总数。

[逐项合并日志](results/live-regression/unittest.txt) · [环境、命令和测试文件摘要](results/live-regression/environment.json) · [时间和退出码](results/live-regression/exit.json) · [逐模块计数及例外](results/live-regression/summary.json)

|项目|记录|
|---|---|
|应用|[7000a15e161f81d97206bcac4ead3bba32348328](https://github.com/WJY0413/overseas-marketing-workbench/tree/7000a15e161f81d97206bcac4ead3bba32348328)，6.1.0 RC3c|
|源码路径|`/workspace/next/live/candidate`|
|隔离分支及证据父提交|`codex/6.1.0-coldpath`，`70745911ce6608645fffa04e00dbabb02e275bea`|
|执行环境|Debian 13，Linux 6.18.64 x86_64，4 核配额、16 GiB，Python 3.12.14，Chromium 156.0.8078.79，Playwright 1.62.0，Node 24.22.3|
|实际时间|2027-01-02 北京时间 08:33:41 至 08:36:33，unittest 报告 168.658 秒，外层命令耗时 172.114 秒|
|唯一跳过|[第 339 行](results/live-regression/unittest.txt#L339) `test_workbench_update.WorkbenchUpdateTests.test_preview_then_install_preserves_operator_data`。原有 skipUnless 检测不到 pwsh 或 powershell，原因为 `PowerShell required for installer integration`。其余 13 项更新用例通过。|
|警告|原样保留 6 处弃用警告，涉及 Starlette 模板参数顺序、中间件装饰器及 AnyIO BlockingPortal 别名。|
|日志 SHA256|`ae4c9e83413b646e67f3d188884f1f10fd0285c16befc5b3d2776f9ff621cd2a`|
|既有 Linux amd64 镜像文件|`/workspace/Workbench-6.1.0-live-7000a15-linux-amd64.tar`，只读核对 SHA256 `2e2fb29140ab2a31775f8f1910db156d4434af81863f20a2d4028e1b7a3f87af`，没有重建、加载或启动容器。|

## 命令与核对

执行前后均将固定源码目录中的 336 个文件对照 Git 归档核验，含 335 条 SHA256 清单记录和清单本身。没有额外 .env 或 data 目录。排除生成的 `__pycache__`。以独立临时 HOME、TMPDIR、XDG 配置和工作台数据目录，使用环境变量白名单，演练开启、退信扫描关闭。没有继承邮箱凭据、代理令牌、用户配置或客户库路径。临时根目录退出时清理。

[原采集命令和环境封装](results/live-regression/capture-command.txt)记录了实际调用与校验，保留作审计。以下是其中在隔离环境内执行的原命令。

```sh
cd /workspace/next/live/candidate
/workspace/rc/bin/python -m unittest discover -s scripts -p 'test_*.py' -v
```

从证据提交根目录可只读复算，不启动应用。统计程序用语法树读取测试名称，将 28 个测试文件的 327 个方法与日志中 327 个唯一结果逐项核对，另核验原始输出、退出状态及测试文件散列。与 RC3b 相比新增的是已有的 3 项通知测试。

```sh
cd /workspace/cold
sha256sum -c SHA256SUMS.txt
python -I benchmarks/results/live-regression/recount.txt | cmp - benchmarks/results/live-regression/summary.json
```

## 本轮实际覆盖

|范围|本次确认|边界|
|---|---|---|
|收件箱|[假 IMAP 与本地接口](../scripts/test_mail610.py)验证首次取回 50 封，再次同步为 0，向前补 3 封，部分抓取失败后补齐 2 封，UIDVALIDITY 换代后旧条目失效。另验线程、未读、按需正文、附件、HTML 转义和跨站拒绝。|合成数据，未连接真实邮箱。首收条数不代表页面已在 1 秒内显示。|
|原页通知|[3 项异步用例](../scripts/test_inbox_live610.py)验证先提交后订阅、并发等待与容量保护、客户端取消释放。|本轮没有重新测量原页 DOM。此前同版[原页 40/40](LIVE.md)在已有 IDLE 下免点击显示 50 封，[交互记录](results/live/views.jsonl)覆盖账号边界、未读筛选、焦点、选中项、表单和滚动。|
|发送和队列|[队列安全](../scripts/test_queue_safety.py)用 FakeSMTP、模拟飞书调用和网络拦截检查批准快照、抑制、附件、防重、暂停及恢复。[回环 SMTP](../scripts/test_protocol610.py)接受一次后丢失最终 250，临时服务退出重开，MCP 与 Hermes 重放同一操作，显示“接受状态未知、待核实”，没有再次提交。|演练为默认值。专用模拟与协议夹具在隔离进程内测试非演练分支，协议服务只允许连接其临时 127.0.0.1 接收端。没有真实投递。|
|通讯录及客户库|[独立来源和分页](../scripts/test_mail610.py)验证本地分组、大小写去重、按需查询另建的 51 行合成 SQLite 来源、字段映射、分页、检索和源文件字节不变。[读写路径](../scripts/test_readpaths610.py)覆盖首次写入、手工录入、锁与回放。|没有挂载实际客户库或 BDDB，没有做大库同步。|
|前端及业务|离线 Chromium 覆盖草稿勾选、批量表单、CRM 切换与历史返回、模板富文本、签名、计划预览等。另有 Node、本地 ASGI 和临时 SQLite 测试，含客户导入、退信、计划、模板版本和报表。|原生桌面生命周期含模拟窗口和临时目录。没有操作桌面，也没有重跑 Docker CRM 性能样本。|
|Codex MCP / Hermes|[stdio 声明与合成注册](../scripts/test_mail610.py)、[本地代理](../scripts/test_agent610.py)、[临时配置](../scripts/test_codex_bundle.py)和回环协议用例覆盖授权、草稿、用户审批、批准后入队、重放和拒绝越权。插件注册上下文由夹具提供。|没有安装全局插件或连接实际 Codex、Hermes 宿主。未逐个验证所有操作在真实宿主中的交互。|

## 保留项

以下仅引用同一候选的既有证据，没有重新取样。

|项目|状态|
|---|---|
|[原生冷 IDLE 首收 50 封](LIVE.md)|Chromium / Linux WebKit P95 1384.311 / 1022.212 ms，均超过 1000 ms。|
|[Linux Docker CRM 可操作](DOCKER-CRM.md)|WebKit / Chromium P95 1696.212 / 1324.452 ms，各 n=20，包含合成转发开销。未测普通直连，未设门槛。|
|[Linux 万封争用](LIVE-CONTENTION.md)|C 的 P95 1364.114 ms，本轮通过，20 对中只有 8 对更快，不能认定稳定改善。|
|[完整服务激活](LIVE-DOCKER.md)|Docker 服务 RSS / PSS 中位数 77.31 / 71.06 MiB，没有预设门槛。|
|新版 macOS 原生安装|待验，保留旧版现装|
|Apple Silicon|待验|
|Mac Docker|待验|
|Safari|待验|
|VoiceOver|待验|
|真实缩放|待验|
|实际 Codex MCP 宿主|待验|
|实际 Hermes 宿主|待验|
|真实授权 IMAP|待验|
|长期 IDLE|待验|
|长期能耗和硬件唤醒|待验|
|PowerShell 安装|待验|
|独立签字|未取得|
|妙搭|可选，未接入真实租户|

本轮记录来自原命令的合并输出、退出码和文件校验。项目事件日志仅是步骤摘要，未采集完整平台事件流。
