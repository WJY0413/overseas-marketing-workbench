# 6.1.0 N2 · 首次启动与发信时段

[产品需求](../docs/PRD-first-run.md) · [Mac 构建与使用](../macos/README.md) · [应用源码](https://github.com/WJY0413/overseas-marketing-workbench/tree/40cebcbca55ecbacaf13510b78b788b422afa405) · [原始记录](results/onboarding)

新增的设置流程已在 Linux 隔离环境走通。37 项定向测试通过，0 失败，0 跳过。另有 Chromium 和 Linux WebKit 各一条完整操作路径。没有实际登录或发信。Linux 阶段未编译 macOS 应用。[后续 Mac 安装与复测记录见下文](#macos-追加验证--workbench-610-构建-6105)。

## 窗口内容预览

以下为 Linux WebKit 对私有子进程的真实页面截图。窗口外框、菜单栏和系统控件仍需在 Mac 验收。测试地址来自保留域名。

![首次选择](results/onboarding/webkit-home.png)

![设置新发件邮箱和市场时段](results/onboarding/webkit-send.png)

[收件配置](results/onboarding/webkit-receive.png) · [窄窗深色入门页](results/onboarding/webkit-guide.png)

## 固定对象

|对象|标识|
|---|---|
|原生 N1 应用|1ca5e505113fab697f6d0141220462a7dd602cbf|
|PRD|073f4e22dde28b1eee97446309252f47a38f2bc7|
|N2 应用|40cebcbca55ecbacaf13510b78b788b422afa405|
|[GitHub 源码 ZIP](https://codeload.github.com/WJY0413/overseas-marketing-workbench/zip/40cebcbca55ecbacaf13510b78b788b422afa405)|/workspace/Workbench-6.1.0-native-40cebcb-source.zip|
|本次下载 ZIP 的 SHA256|81225c48d6ec38a7c1fa480b845592cefe79fadde856348b36fa65af335c4fd5|
|应用提交 SHA256SUMS.txt 的 SHA256|e6909e6392056b82e7654a6b5b8907f66a8c13a8e335f93a4d8f0ef8a7ca9b48|
|检出目录与资源包|/workspace/cold · /workspace/next/setup-lbIxzK/N2|
|隔离分支|codex/6.1.0-coldpath|

[归档检查](results/onboarding/verify.txt)比对 451 条清单、清单文件本身以及 ZIP 全部文件名。再次下载若 GitHub 重新压缩，按提交和内含清单核对。应用提交之后的本页、图片、事件摘要及日志只用于复核。测试先于提交完成，随后比对已搬迁资源包内的 92 个程序文件，字节与 GitHub 固定应用提交相同。未校验 Apple Mach-O。构建只取锁定依赖和程序目录，截图和测试工具不进入运行包。

## 验证覆盖

|证据|结果与边界|
|---|---|
|[Linux 资源构建](results/onboarding/N2.build.txt)|内嵌 Python 3.12，31 份锁定依赖，资源目录移动后启动。未分发运行时。|
|[原生子进程与引导](results/onboarding/native.txt)|12/12。首次引导、跳过、重进、阶段续接、旧配置优先、来源校验、密文、重复提交、确认移除、原发件表单、私有目录和只读工具。模拟替换文件失败后原内容可读，未做硬件断电实验。|
|[原有业务与协议](results/onboarding/shared.txt)|20/20。收件增量与 UID 变更、附件按需读取、原页通知机制、通讯录与独立客户源、读写等价、模板、审批和重启、回环 SMTP 丢失最终响应。保留 Starlette 弃用提示。|
|[调度器](results/onboarding/queue.txt)|5/5。夏令时、午夜重复小时与配额、次日窗口、登录中窗口关闭和每日限额延期。均使用模拟传输。|
|[浏览器操作](results/onboarding/browser.txt)|Chromium 156.0.8078.79、Linux WebKit 26.5 各一次。1180 × 760 浅色和 360 × 740 深色。键盘打开收件页、填入飞书参数后改为合成域、清空授权码、时段增删与冲突纠错、回读、菜单对应的侧栏入口、通讯录与重启。两端均无页面异常或站外请求。使用原浏览器夹具，保留其宿主依赖检查提示。|

- 收件测试在保存后重启，点击刷新才创建一次模拟客户端，检查真实登录参数、TLS 选项和只读文件夹选择。合成 51 封，当前页显示最近 50 封，移除配置后本机仍有 50 条索引。客户端由测试替代，没有验证服务商 TLS 握手、凭据或真实邮件。浏览器流程另用 Python 审计钩子禁止连接和域名解析。
- 新发件邮箱的两次并发提交得到一次 303、一次 422。数据库仅一个目标账号，无草稿或活动记录。伦敦冬夏两季的 09:30 分别对应 UTC 09:30 和 08:30。浏览器保存纽约时区、24 封和固定 7 分钟，原发件页面读回 420 秒。未实际等待队列投递。
- 在全新目录，保存收件邮箱及拒绝无效时段后，健康端点均显示完整业务核心未加载。只有有效发件配置才走原有业务初始化与写入路径。既有待恢复任务仍遵循原启动规则。
- 开发中发现 Linux WebKit 的原生下拉框裁字，改用中文市场选项、自定义时区入口及适配后的控件。上方截图和统计只取最终结果。中间版本的界面走查未计入最终样本。

## 复核

Linux x86_64，内核 6.18.64，glibc 2.41，Python 3.12.14，cgroup CPU 配额 400000/100000。原始退出码和样本数见[摘要](results/onboarding/summary.json)。在本云环境已有工具和隔离目录下，从证据提交根目录执行以下命令。脚本按顺序重放等效命令，原采集有部分套件同时执行，时间仅用于诊断。

```sh
sha256sum --quiet -c SHA256SUMS.txt
sh benchmarks/results/onboarding/replay.sh
grep -hE '^Ran |^OK$' benchmarks/results/onboarding/{native,shared,queue}.txt
```

## Linux 阶段结束时的待验项

- 等 RC3c 的独立 Mac 对照结束后，再按 [Mac 操作说明](../macos/README.md)核对可用的空白隔离目录和已有运行时。不得覆盖旧资料。单独记录 arm64 编译、签名、Finder 启动、⌘7、WKWebView、缩放、VoiceOver、退出与功耗。Safari 和 Mac Docker 单列。没有 Apple 签名、公证或发布结论。
- 实际 Codex MCP 与 Hermes 宿主未联调。真实 IMAP 授权、飞书租户、长期 IDLE 和能耗均未验证。当前原生候选锁定演练模式，收件与发件授权码独立，本机密钥与密文位于同一私有目录。尚无 OAuth、文件导入或按星期排程。独立签字待补。Windows PowerShell 与妙搭不作为此次 Mac 引导的前置条件。
- 此轮未重跑性能基准或构建 Docker。RC3c 的原生冷 IDLE 50 封 P95 仍为 1384.311 / 1022.212 ms，均超过 1000 ms。Docker 合成转发 CRM 页面 WebKit / Chromium P95 1696.212 / 1324.452 ms，完整激活服务 RSS / PSS 77.31 / 71.06 MiB，均无既定门槛。万封争用曾单轮通过，尚无稳定改善结论。上述数据仅属于 RC3c。

## macOS 追加验证 · Workbench 6.1.0 构建 610.5

[修复提交](https://github.com/WJY0413/overseas-marketing-workbench/commit/945c29c64c828aef5b8067678e6701788187fa17) · [安装包检查](results/onboarding/mac-6105-check.json) · [测试日志](results/onboarding/mac-6105-tests.txt)

2027-01-02，Mac mini，Apple M6，16 GiB，macOS 27.0，arm64。先用 N2 固定 ZIP 构建 610.4，再针对实机重现的空白窗口标题修复。实际安装位置为 ~/Applications/Workbench.app。保留 N1 原包和原生演练目录，未迁移或替换数据库。RC3c 的原生与 Docker 对照不变。

|检查|观察|
|---|---|
|版本|本机 Swift 编译，使用现有 Homebrew Python 3.12.16 和 31 项锁定依赖。构建 610.5 的可执行文件 SHA256 为 e05a464403e7f98a965f3bfdfa7e6893825627b221b5cb9833fbe5a992d7ac07。安装后严格签名校验通过。采用本地 ad hoc 签名，未公证，依赖本机解释器。|
|临时合成目录|两次构建分别运行同一套 12 项测试，最终版 12/12，0 失败，0 跳过。覆盖新资料目录的欢迎页启动信号、继续和跳过、手动收取模拟信头、送信规则回读、并发提交及私有会话。没有把重复测试计作新增覆盖。|
|实际应用入口|已有演练资料，打开应用直接进入收件箱。⌘7 进入使用引导。首次安装到空白资料目录的 Finder 自动首屏仍需单列验证。本机工具发现返回 9 个只读工具，未调用真实用户宿主。安装包检查脚本本身不打开窗口，窗口情况来自另外的操作观察。|
|实际表单试用|610.4 选择填入飞书参数，IMAP 主机和端口为 imap.feishu.cn 与 993。删除第二时段、选纽约时区、每日 24 封、固定 7 分钟，预览同步变化。新增空时段出现校验提示。没有填写凭据、保存测试账户或在当前用户资料中发起收信。原生测试进程的持久化在独立临时目录进行。|
|复现与修复|610.4 从欢迎页和快速入门分别进入「添加收件邮箱」，两次页面正确而窗口标题为空。原实现只在导航完成时读取一次标题。610.5 额外监听 WebKit 标题变化，空值回退到 Workbench，退出时解除监听。没有定时轮询。|
|实际修复复测|610.5 在同一台 Mac 依次打开收件箱、⌘7 欢迎页、添加收件邮箱、设置发信时段、快速入门、继续添加邮箱、⌘7 欢迎页。两次收件配置均显示正确的窗口标题。发信时段页面显示默认伦敦两段规则，未保存前一次的试填值。|
|未覆盖|未验证真实邮箱授权、长期 IDLE、VoiceOver、功耗、分发或该构建的 Docker 和实际宿主。没有借用旧版性能数据，没有对外发信。|

复核使用 [Mac 构建说明](../macos/README.md) 的 --host-python 路径，输出到新的临时目录。在固定修复提交根目录，使用已有隔离 Python 和新构建的绝对路径。

```sh
shasum -a 256 -c SHA256SUMS.txt
"$BUILD_PY" -I -B scripts/verify_native_macos.py "$bundle"
WB_TEST_NATIVE_PAYLOAD="$bundle" DRY_RUN_EMAIL=true "$BUILD_PY" -B -m unittest -v scripts.test_native610 scripts.test_setup610
codesign --verify --strict "$bundle"
shasum -a 256 "$bundle/Contents/MacOS/Workbench"
```

上述观察为人工可复核的操作记录，未采集完整系统事件流。截图区仍是早期 Linux WebKit 对照，不用作 Apple 平台证据。
