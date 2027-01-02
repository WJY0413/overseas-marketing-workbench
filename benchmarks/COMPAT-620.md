# Workbench 6.0.5 到 6.20 RC 2 的功能与成本审查

**结论**　当前 Mac 候选适合用合成数据演练。要替代旧版实际外联，首先要解决保存后的草稿无法预览，明确正式发送的授权方式和关窗后任务如何运行。保留旧版及独立资料目录。审查只追加证据，未调整权限、产品行为或发布标签。

- A 为 [v6.0.5](https://github.com/WJY0413/overseas-marketing-workbench/tree/7ee8335d441471082b84f20d5f0012a0086e53cf)，旧桌面产品面向 Windows。
- B 为 [v6.20-rc.2](https://github.com/WJY0413/overseas-marketing-workbench/tree/f35d467ad0c6b1c1d51c58be04eb5e39018b2d90)，Mac 构建号 620.2。验收脚本核对暂存包内 96 个应用文件与 B 一致。没有读取 Mac 现装、真实邮件或客户库。
- [标签差异](https://github.com/WJY0413/overseas-marketing-workbench/compare/7ee8335d441471082b84f20d5f0012a0086e53cf...f35d467ad0c6b1c1d51c58be04eb5e39018b2d90) 涉及 503 个文件，含大量测试和原始证据。单看 app/ 为 57 个文件、增加 5,825 行、删除 896 行。两树间没有文件被删除。代码量增加和进程负担下降可以同时成立。

## 可以复现的差异

[原始结果](compat620/preview.jsonl) 第一行 A，第二行 B。Linux 无头 Chromium 156.0.8078.79 和 WebKit 26.5 分别用旧桌面回环入口、原生包 Python 入口加载同一份合成 SQLite 草稿。B 通过一次性握手建立私有会话。两边的工作台、客户、发件邮箱、设置、模板、发送记录、计划、LinkedIn、规则、合规、队列交接状态、报表、同步状态和草稿预览共 15 个 GET 均为 200。没有覆盖所有写操作或实际系统窗口。

1. **保存后的正文预览失效。** 直接点击工作台待审核邮件的预览按钮。两个版本的响应体均含测试正文，弹窗中 iframe 均可见。A 两个引擎都能看到正文。B 两个引擎都明确报 frame-ancestors 拒绝加载，2 秒内正文不可见。[工作台](../app/templates/index.html#L629)用 iframe 读预览地址，[原生入口](../macos/native_host.py#L119)向所有响应追加禁止嵌入的策略。模板编辑器的 srcdoc 是另一条路径。建议只对审核后的同源预览路由设计受限展示，保留沙箱、禁脚本、防外站嵌入和主页面保护。需在实际 WKWebView 复验。
2. **旧本地调用方式不再通用。** 无会话读取 /api/sync/bd-database/status 从 200 变为 403。B 正常会话可读。需要依赖本机 HTTP 的旧脚本单独适配，禁止为兼容而绕过会话。未对所有工具逐个试写。

## 源码核对

[静态清点和实测摘要](compat620/summary.txt) 比较 app/main.py 中 70 组 HTTP 方法及路径，扣除 Depends 后参数名均保留。app/models.py 中旧 18 张 ORM 表全部存在，新加 draft_images。直接由 SQLite 维护的索引表不计入 ORM。旧 12 份页面模板、10 份 Skills 和 scripts/test*.py 的 307 个测试标识仍在，B 分别为 18、10 和 364。函数名保留无法保证响应、权限、数据迁移或测试断言不变。[既有 B 回归](results/620/regression.txt) 363 通过，历史 Windows 安装器 1 项跳过。此次没有重跑全套。

|业务|6.20 Mac 候选的实际边界|依据|
|---|---|---|
|多邮箱、时段、审批、轮发、队列、退订、额度、报表|共享核心保留。A 默认演练，可在未锁定时切换。B 原生入口强制演练，界面仍提供真实发送选项但保存被拒绝。模拟结果标记 simulated。包括飞书原生回复在内，不能据此认定正式发信可用。|[入口](../macos/native_host.py#L201) · [设置](../app/main.py#L1139) · [队列](../app/services/queue.py#L1344)|
|关窗后的任务|A 收到托盘继续运行。B 隐藏或最小化保留进程，关最后一个窗口或退出会收尾并停止同步及调度。没有等价的静默自启。无窗口只读访问不会代班调度。|[生命周期](../macos/README.md#L37) · [退出](../macos/Workbench.swift#L350)|
|退信、反馈|保留手动扫描入口。原生启动固定关闭定时退信扫描。NO-GO 反馈依赖的收件人变量被清空，演练生成前也要校验。禁发名单和退订本身仍保留。|[扫描](../app/main.py#L1112) · [反馈](../app/services/nogo_feedback.py#L44)|
|CRM、LinkedIn、外部主库|客户筛选、导入、内置库仍在。原生启动把外部 BD SQLite/JSON 和 LinkedIn 主库路径置空，LinkedIn 自选路径被锁。新通讯录只读挂接与旧主库同步用途不同。外部个人主页、新窗口被拒绝，页面点击样式仍可能显示已打开。|[库设置](../app/main.py#L1164) · [导航](../macos/Workbench.swift#L187) · [点击](../app/templates/linkedin_connections.html#L112)|
|模板、图片、附件|编辑器插图单张上限 1.5 → 5 MiB。相同内容可共享，逐封仍有图。损坏或不支持的内嵌图片会拦截。旧库读取不代表新库可向下兼容，切勿让旧程序直接打开含共享图片引用的新库。|[格式](../app/services/inline_images.py) · [回退注意事项](../macos/README.md#L17)|
|桌面维护和工具|旧 Windows 托盘、手动更新与回退、打开数据目录菜单没有等价 Mac 流程。源码保留 10 份 Skills，Mac 打包没有自动安装它们。旧 MCP 历史和队列查询仍在，增加按需只读工具及 Hermes 接口，实际宿主另验。|[旧版说明](https://github.com/WJY0413/overseas-marketing-workbench/blob/7ee8335d441471082b84f20d5f0012a0086e53cf/README.md) · [打包](../scripts/build_native.py#L128) · [菜单](../macos/Workbench.swift#L290)|
|新增能力|独立 AppKit 窗口、首次配置、通用 IMAP 收件箱和原页更新、正文与附件按需读取、轻量通讯录。用户配置的服务商权限、长期 IDLE 与真实宿主仍需验收。|[使用说明](../macos/README.md) · [合成回归](results/620/regression.txt)|

## 本轮同机性能对照

[完整样本](compat620/paired.jsonl) 使用 Linux x86_64、Xeon Platinum 8573C、4 核配额、16 GiB、Python 3.12.14 和同一运行依赖。服务入口为 A 的 Uvicorn app.main 和 B 的 app.server，每次新进程和新临时目录，使用相同生成器及各版默认模板，1,000 家公司、1,000 人、100 份 8 KiB 草稿、1 个模拟发件人。禁出站，未开收信或退信扫描。顺序 ABBA BAAB，每版四次，未清系统缓存。以下为中位数。仅计服务和回环 HTTP，排除窗口、浏览器、渲染和整机。小样本不推断长期功耗或 P95。

|指标|A|B|
|---|---:|---:|
|启动至健康响应 ms|1289.17|396.63|
|就绪后空闲 RSS / PSS MiB|72.12 / 69.53|27.12 / 24.61|
|空闲 5 秒服务 CPU ms|40|0（计数无可见增量）|
|启动加首次工作台请求 ms|1432.02|509.71|
|工作台重复请求 ms，20 次|16.48|6.25|
|首次 CRM / 发送记录 ms|44.53 / 21.61|37.85 / 15.95|
|首次模板 / 设置 / 计划页 ms|19.10 / 38.48 / 14.18|27.34 / 36.74 / 23.13|
|首次规则页 / 重复请求 ms|12.74 / 4.79|1214.44 / 4.14|
|启动加同次七页各首次请求之和 ms|1610.76|1746.37|
|七页后 RSS / PSS MiB|79.19 / 76.60|69.05 / 66.47|

就绪后等 1.3 秒再观察 5 秒。其后按表中次序逐页请求，每页首次后另做 5 次重复。累计值逐试次相加再取中位，排除空闲等待和重复请求的耗时，重复操作可能预热后续访问。新版改善限于部分路径，第一次需要完整业务核心的规则页承担了明显补加载成本。不能把约 62% 的空闲 RSS 降幅用于完整业务，七页后仅降约 13%。

## 千封任务的数据边界

没有 6.0.5 对 620.2 的同条件千封配对。历史[图片和队列对照](CAMPAIGN.md)是 610.5 对 610.7，排队后库含辅助文件 141.35 → 40.06 MiB，服务峰值 RSS 184.50 → 95.08 MiB。旧场景晚于计划 347 封，新场景 0 封。

[最近对照](620.md) 为 610.9 对 620.2，各一次 Linux 服务合成任务，四个邮箱各 250 封，97 词、个性化开头及同一张 PNG。CPU 162.34 → 148.37 核秒，运行中进度 P95 52.27 → 46.61 ms，峰值 RSS 89.34 → 87.67 MiB。整批提交单次 2.04 → 4.21 秒，隔离测试未稳定复现翻倍。新版 60 秒后仍有 79.86 MiB，较任务前多 6.52 MiB。模拟接收端核对无重复遗漏，未验证真实投递。后续见 [待办 #8](https://github.com/WJY0413/overseas-marketing-workbench/issues/8)。

## 复核

使用上述两标签及本目录所在证据提交，在仓库根执行。配对测试的驱动需要 psutil，浏览器验证使用既有 Playwright 和本地引擎，测试目录自动移除。实际运行目录为 /workspace/cold，运行解释器为 /workspace/env/bin/python，暂存包为 /workspace/v620/final/payload。未安装新依赖。浏览器环境变量沿用 /workspace/next/live/env，记录的[警告](compat620/preview.stderr.txt)为原夹具跳过主机依赖检查，两引擎均启动成功。

```sh
python -B benchmarks/compat620/review.py benchmarks/compat620/paired.jsonl | diff - benchmarks/compat620/summary.txt
python -B benchmarks/compat620/paired.py /workspace/env/bin/python > /tmp/paired-new.jsonl
. /workspace/next/live/env
python -B benchmarks/compat620/audit.py /workspace/v620/final/payload /workspace/env/bin/python > /tmp/preview-new.jsonl
```
