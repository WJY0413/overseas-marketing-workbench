# Workbench 6.1.0 N1 · 原生入口交接和 Linux 验证

**已交付 macOS 原生窗口源码与两种打包方式。尚未在 macOS 编译、启动或安装。** Linux 验证了应用包内的 Python 程序、隔离、数据持久化和邮件功能。N1 是独立开发候选。请在 Mac 的 RC3c 对照结束后再按[构建与实机步骤](../macos/README.md)验证。

## 固定身份

- GitHub 隔离分支 `codex/6.1.0-coldpath`，应用提交 [1ca5e505113fab697f6d0141220462a7dd602cbf](https://github.com/WJY0413/overseas-marketing-workbench/tree/1ca5e505113fab697f6d0141220462a7dd602cbf)。[Swift 主入口](../macos/Workbench.swift)、[私有后端入口](../macos/native_host.py)、[离线构建](../scripts/build_native.py)、[Mac 无窗口验证](../scripts/verify_native_macos.py)。源码根目录 `/workspace/cold`。
- 本机构建的源码档 `/workspace/Workbench-6.1.0-native-1ca5e50-source.zip`，SHA256 `29e18d3fef3d28a583c6d130d83ee842ac257b6e23c5456653537d5a7a2a4e26`。用 `git archive --format=zip --prefix=Workbench-6.1.0-N1/ 1ca5e505113fab697f6d0141220462a7dd602cbf` 生成。已对照内含清单核准 416 个文件。GitHub 自动生成的 ZIP 可有不同封装，按固定提交和包内清单核对。
- [环境与摘要](results/native-n1/identity.json)列出 Linux 试验目录、文件计数和按相对路径排序的内容清单摘要。资源包位置为 `/workspace/next/mac-native-Ahskhu/Moved verified`。程序 88 个文件及 Hermes 的三个文件与应用提交相符。资源包明确没有 Mac 可执行文件。绝不能把它改名为 .app 交付。
- RC3c 固定基线 `7000a15e161f81d97206bcac4ead3bba32348328`，原目录 `/workspace/next/live/candidate`。保留 [冷启动定位](IDLE-START.md) 和 [此前 327 项回归](LIVE-REGRESSION.md)。既有 Linux amd64 Docker tar `/workspace/Workbench-6.1.0-live-7000a15-linux-amd64.tar` SHA256 仍为 `2e2fb29140ab2a31775f8f1910db156d4434af81863f20a2d4028e1b7a3f87af`。没有重建、重启或把 RC3c 镜像标为 N1。

## 实施与验证

Swift / AppKit 管理应用生命周期，系统 WKWebView 承载沿用的业务页面。启动本次子进程后即可创建 WebKit 视图。通过管道等待服务就绪，不等首次 IMAP 同步再打开页面。增加窗口启动凭证、受限本地会话和只读工具套接字。沿用单一后端、单实例锁、恢复检查及审批规则。程序安装包与数据分离，未访问现装或用户资料。外部解释器版仅用于本地开发，独立分发目标使用内嵌运行时构建。

|Linux 合成检查|结果|证据与范围|
|---|---|---|
|内嵌资源打包及搬迁|通过|[构建记录](results/native-n1/packed.out)，复用锁定的 31 个包。单独的 Python 3.12.14 运行时复制进资源树，整体换目录后运行。|
|资源和进程集成|6/6|[最终日志](results/native-n1/final-native.err)，启动凭证防重用、Host 和 Origin、惰性激活、拒绝陌生资料目录与链接、重复启动、父管道 EOF、监听清理、旧会话失效、联系人跨重启保留、MCP stdio 和合成 Hermes 装载。|
|共享业务核心|20/20|[回归日志](results/native-n1/shared.err)，含 UIDVALIDITY、惰性正文和附件、原页通知、通讯录查询、模板、计划、读写竞争、审批和重启、回环假 SMTP 丢失最终 250 后禁止重发。原有 Starlette 弃用提示保留。该轮之后只改了构建程序的标准库预编译，不再重复运行共享测试。|
|两个引擎的首收功能|4/4|[最终原始记录](results/native-n1/final-receipt.out)，两个引擎各两种时序。全部一条 IMAP 会话、一次信头获取、一次收件箱导航、50 封正确排列且未读。另验证 HttpOnly 会话、同源表单保存合成联系人。|

首次开发测试[有 1 项失败](results/native-n1/native1.txt)。测试原先假定空库打开模板也不激活完整业务核心。实际需要初始化默认模板。[更正断言后的记录](results/native-n1/native2.txt)分别核对空库首访与已初始化库重启后的只读路径。随后增加缓存搬迁断言。没有删除失败路径或修改初始化、审批、调度及重发规则。

## 冷启动和差异

1. [模板缓存复核](results/native-n1/cache.txt)发现原缓存键带构建绝对路径，移动后收件箱、邮件外框和导航模板 0/3 命中。改用独立缓存目录内的模板名作为键，继续由 Jinja 校验源内容。[移动后 3/3 命中](results/native-n1/cache.out)，变更源码的负例也通过。
2. 在 [导入探针](results/native-n1/stdlib.py)运行期间，内嵌解释器原本要在每次启动时[现编译 138 个标准库文件](results/native-n1/counter-before.txt)。打包时只预编译依赖检查涉及的标准库文件。相同导入序列[现场编译降至 0](results/native-n1/counter.out)。该次进程 CPU 观察为 908.12 → 200.75 ms，前后各一次，未隔离共享宿主负载。资源文件总字节 125207463 → 129683345，增加约 4.27 MiB，属于 Linux 验证包的磁盘成本，不代表 RSS 或 Mac 包体。启动时仍使用 -B 禁止写回。探针从审计钩子注册之后统计，未包含解释器更早的初始化。
3. IMAPClient 驱动由已有 IDLE 线程按需导入。窗口可先查看本地索引。合成夹具刻意扣住假 IMAP 首次应答，直至页面显示空列表并输入搜索文字。应答后不点击、不重导航，等 50 个主题、未读标记、布局、首行进入视口，跨两帧复查，再检查输入和焦点。正常应答路径覆盖首屏读取索引或首屏就绪后收到通知的情形。

### 最终资源包的单次功能记录

每格只有一次。单位为 ms，从创建私有 Python 进程前算起。引擎已启动，新建空白页和临时资料目录，未清 OS 缓存。计入驱动转发与可见检查，未计 Swift 和系统 WebKit 进程启动。没有量产 P95 或跨平台推断。

|Linux 引擎|假 IMAP 首次响应|服务握手|首屏 load|解除等待|首次 IDLE|确认 50 封可见|
|---|---|---:|---:|---:|---:|---:|
|Chromium 156.0.8078.79|页面输入后应答|879.161|1247.278|1433.455|1588.175|1660.632|
|Chromium 156.0.8078.79|立即应答|750.260|1195.938|—|960.724|1422.246|
|Linux WebKit 26.5|页面输入后应答|264.233|551.506|651.549|862.273|971.810|
|Linux WebKit 26.5|立即应答|298.829|680.459|—|522.880|974.423|

立即应答的 Chromium 单次仍高于 1,000 ms。WebKit 单次低于目标，无法判定达标。保留[外部解释器开发样本](results/native-n1/mail1.jsonl)及[预编译标准库之前的内嵌样本](results/native-n1/first-receipt.out)，后者立即应答分别为 1932.659 和 1643.988 ms。这些是不同打包阶段的功能检查，未配对，不用它们估计稳定提升。RC3c 原生冷 IDLE 先等健康响应及 IDLE 再导航，P95 1384.311 / 1022.212 ms 的失败结论不变。

## 复核及剩余验收

从本证据提交运行下列两个命令可离线复核序列、计数、文件摘要及未通过的开发记录。

```sh
sha256sum -c SHA256SUMS.txt --quiet
python -B benchmarks/native_report.py
```

[Linux 采集命令](results/native-n1/commands.txt)、[中间构建及退出码](results/native-n1/run-payload.txt)、[最终构建及退出码](results/native-n1/run-final.txt)、[首收夹具](native_mail.py)与[既有驱动提示](results/native-n1/final-receipt.err)均留档。无真实账户、客户库、外发、宿主注册或新依赖。合成环境只允许假 IMAP 连接指定回环端口。未做新 Docker、全量套件、整机负载或能耗验收。

- 交接入口为 [Mac 构建和验收步骤](../macos/README.md)。当前 Linux 主机没有 swiftc、AppKit 或 Apple SDK。已有 Mac 验收在 RC3c 对照后使用固定 N1 提交。需记录本机工具版本、编译结果、代码签名、二进制摘要、是否内嵌解释器及实际启动退出。没有远程操作 Mac。
- Swift 程序的 --mcp、Finder、窗口、菜单、WKWebView、权限提示、下载确认、VoiceOver、真实缩放与 Safari 均待验。Linux 的 stdio 测试直接调用打包的 Python 入口。真实 Codex、Hermes 宿主未接入。工具写操作默认关闭。
- Apple Silicon 实机、Mac Docker、真实授权 IMAP、长期 IDLE、能耗、独立签字和分发公证仍缺。历史 Windows PowerShell 安装脚本不阻塞 Mac 验收。妙搭可选。没有合并或发布。
