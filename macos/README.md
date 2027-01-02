# Workbench 6.1.0 · macOS 原生入口候选 N2

N2 延续 [N1](https://github.com/WJY0413/overseas-marketing-workbench/tree/1ca5e505113fab697f6d0141220462a7dd602cbf) 的原生窗口，沿用 [RC3c](https://github.com/WJY0413/overseas-marketing-workbench/tree/7000a15e161f81d97206bcac4ead3bba32348328) 的业务契约。Mac 是主产品，Linux Docker 沿用共享核心。这里交付的是 AppKit 源码及本机构建程序。Apple Silicon 编译和实际窗口行为待 Mac 验收。请先完成独立的 RC3c 对照，保留其安装和运行目录。

## 首次启动

按[首次使用 PRD](../docs/PRD-first-run.md)实现。打开后任选一项，跳过也可直接使用通讯录。要重新配置可按 ⌘7 或从侧栏选择「使用引导」。没有保存的内容不会在退出后保留。

1. **添加收件邮箱**。在服务商管理端确认支持 IMAP 并取得客户端授权码。填写邮箱、服务商提供的 TLS 主机和端口，常用端口为 993。登录名默认使用邮箱地址。飞书参数按钮只填写服务器和端口，需要租户允许第三方客户端。保存后去收件箱选择账号，点击「刷新」读取最近最多 50 封信头。收件按需发起，正文和附件单独读取。暂不支持 OAuth 登录及 PST、EML 文件导入。
2. **设置发信时段**。单独填写发件人和 SMTP 服务器。选定目标市场时区，按当地时间设置 1 至 8 组当天的起止时间。避开相接和跨天，包含周末，夏令时由时区决定。每日上限按当地日计算，间隔以分钟设置。演练可不填 SMTP 授权码。保存不会试发、审批或将邮件加入队列。正式发送始终关闭。修改已有邮箱请到「发件邮箱」，保存修改将重排该邮箱的待发队列。
3. **快速入门**。先在通讯录添加联系人，到模板页准备内容，再到工作台核对客户、发件人和模板。进入工作区后，下一次启动直接进入收件箱。

引导进度和本机收件配置保存在独立资料目录的 data/native-setup.json。已有配置文件优先，不会被引导改写。要更换授权码，展开「已添加的收件邮箱」，勾选确认后移除，再重新添加。本地邮件索引保留，移除不会删除服务器邮件或撤销服务商授权。发件配置复用原业务库。两个授权码使用本机密钥分别加密，密钥也存储在私有资料目录内，未使用系统钥匙串。不应分享资料目录或将其放入源码仓库。只有原生窗口的受保护会话能打开引导，Docker 和工具端不提供配置路由。

## 窗口和业务核心

|方案|决定|
|---|---|
|SwiftUI 或 AppKit 重新实现全部邮件、客户和审批视图|可逐步获得原生控件语义，但这一步需要为表单、附件、确认、筛选和草稿维护新的交互契约。此次沿用已验证的业务页面。|
|Swift + AppKit + 系统 WKWebView|选用。AppKit 直接管理 NSApplication、窗口、菜单、快捷键、上传、下载、确认和退出。系统 WebKit 管理 HTML、CSS、可见性与现有页面脚本，无额外浏览器发行包。|
|Finder 脚本和外部浏览器|保留作历史对照。标签页和服务的生命周期各自独立。|

[Swift 主程序](Workbench.swift)在 Finder 启动后打开一个窗口，新用户先进入使用引导，已配置或已跳过的用户直接进入收件箱。⌘7 随时重开引导。⌘1 至 ⌘6 对应收件箱、通讯录、工作台、客户、模板和发送记录。支持前进后退、复制粘贴、页面缩放和恢复实际大小。保存附件需选择新文件，禁止自动打开或跟随下载重定向。站外链接和新窗口默认被拒绝。页面使用非持久 WebKit 存储，未暴露通用 JS 到本机代码的调用接口。当前业务视图仍是 Web 内容，须在实际 WKWebView 内验收键盘、缩放和读屏。

[本地子进程](native_host.py)使用共享 app.entry、原有数据目录锁、队列恢复和审批检查。新建窗口时并行启动本地核心和系统 WebKit。服务完成初始化和监听后通过私有管道交付一次性启动凭证。此时即可打开页面，IDLE 账户在原有的单个工作线程导入 IMAP 驱动并收取增量。没有额外健康轮询或额外 IMAP 会话。空资料库首次进入模板页会启动业务核心以建立默认模板。已初始化的只读路径可按需加载。

- 仅本次启动绑定的 127.0.0.1 随机端口能提供 UI。首个引导或收件箱请求用管道凭证换取 HttpOnly、SameSite=Strict 会话。校验 Host 和来源，拒绝跨站访问和无合法来源的 UI 写请求。凭证不写入 URL 或命令行。
- 最后一个窗口关闭或 ⌘Q 会释放页面并关闭控制管道，服务停止监听，等已有任务收尾，执行原有 shutdown，释放锁和本机工具套接字。父进程意外退出同样触发管道 EOF。应用不会强杀未完成的业务操作。网络阻塞可能延迟退出。隐藏或最小化保留进程，退出后停止同步和队列，无开机自启或独立守护程序。
- 固定新目录为 `~/Library/Application Support/Workbench-6.1.0-Native-RC`，首次创建使用私有权限和独立标记。拒绝未标记的已有目录及关键路径符号链接。未连接 RC3c、原有业务库或全局配置。默认无账户，真实发送和工具写操作关闭。测试禁止配置真实账户和客户来源。
- 保护范围为专用资料目录、进程环境白名单、专用通信通道、WebKit 内容隔离与应用访问检查。当前本地构建未启用 Apple App Sandbox，没有开发者签名、公证或商店分发许可。能以同一用户身份访问该私有目录的进程位于本机信任边界内。

## Apple Silicon 本机构建

在 RC3c 对照完成后，使用新的源码目录及既有 Apple 开发工具。需 macOS 13+、原生 arm64 Python 3.12 和已有 `requirements-py312.lock` 同版本依赖环境。只读取构建环境中锁定的 31 项发行包，按 RECORD 校验，排除测试工具和未列出的包。构建程序不下载依赖，不配置账户，不覆盖输出，不安装到 Applications。缺工具、运行时、签名许可或依赖就记录缺项并停止。不要修改安全设置。

以下从固定提交根目录运行，`BUILD_PY` 指向已有隔离构建解释器。先检查架构与开发工具，脱离 Rosetta 后才能按 Apple Silicon 计入结果。

```sh
set -eu
umask 077
test "$(uname -s)" = Darwin
test "$(uname -m)" = arm64
xcode-select -p
xcrun --find swiftc
shasum -a 256 -c SHA256SUMS.txt
"$BUILD_PY" -I -B -c 'import sys,platform; assert sys.version_info[:2]==(3,12) and platform.machine()=="arm64"'
lab=$(mktemp -d)
bundle="$lab/Workbench.app"
```

有已核准、可搬迁的 CPython 3.12 独立发行目录时，优先构建内嵌运行时版本。设置 `PYTHON_HOME` 指向含 bin/python3.12 和 lib/python3.12 的干净目录，不可用 venv、含业务内容的路径或不可搬迁的系统框架替代。构建会在新位置验证解释器前缀、依赖导入和静态资源，预编译所需标准库与模板，再用 swiftc 编译原生二进制。检查运行时的动态库依赖和再分发许可仍是发版前工作。

```sh
"$BUILD_PY" -I -B scripts/build_native.py --runtime "$PYTHON_HOME" --output "$bundle"
```

只有已安装的基础解释器时，可在独立空目录用下列命令构建本机验证版。它可以从 Finder 启动，依赖构建机的 Python 绝对路径，不可据此签收自包含分发。

```sh
"$BUILD_PY" -I -B scripts/build_native.py --host-python --output "$bundle"
```

两种模式任选其一。输出只做本地 ad hoc 签名。完成后先做无窗口复核，使用临时合成数据，记录提交、机型、系统、架构、构建方式和输出。脚本只让编译出的入口执行 MCP 工具发现。

```sh
"$BUILD_PY" -B scripts/verify_native_macos.py "$bundle"
WB_TEST_NATIVE_PAYLOAD="$bundle" "$BUILD_PY" -B -m unittest -v scripts.test_native610 scripts.test_setup610
codesign --verify --strict "$bundle"
```

## 实机窗口验收

在用户允许前台操作时，确认上述 N2 资料目录尚未占用，直接在 Finder 双击新构建的 Workbench.app。请勿从旧脚本启动，也不要改动 RC3c。

1. 检查 Dock、菜单栏、使用引导、收件箱和快捷键。首次用演练跳过，重启应进入收件箱，⌘7 能重开。用合成地址和不可投递的测试域名练习时段设置，禁止向真实服务刷新或投递。启动过程中应无需 Terminal、外部浏览器或已运行的服务。确认无账户和演练提示。
2. 用合成联系人验证新建、查重、检索、持久化。验证菜单导航、确认取消、键盘焦点、缩放、VoiceOver、空列表与暗色模式。附件只使用受控夹具，验证取消和显式另存。Safari 独立验收。
3. 分开记录 Swift 主程序、Python 服务和 WebKit 子进程的启动、CPU 与内存。分别检查隐藏和关闭。关闭最后一个窗口后确认本次服务、端口和 agent.sock 消失。再次启动只读回本次合成数据。切勿在真实收发或队列进行中做故障注入。
4. 保留日志及 Mach-O SHA256。退回 RC3c 时正常退出新候选，保留新目录隔离，不转换或覆盖任何旧资料。

## Codex 与 Hermes

Codex stdio 命令为新包内的 `Contents/MacOS/Workbench`，单一参数 `--mcp`。该路径在创建 NSApplication 前直接切换至 MCP 进程。工具发现不启动邮件服务。查询时需要应用已打开。Hermes 待验插件在 `Contents/Resources/integrations/workbench`，只在指定插件进程中设置 `WORKBENCH_NATIVE_PROFILE` 为上述新目录的绝对路径。无需将工具口令写入宿主配置。不要导出到全局环境。

两者均经私有目录中的 agent.sock 访问同一服务、同一份索引。Unix 套接字只接受原有 /api/agent 协议，UI 端口禁止工具路由。N2 原生入口仅公布只读工具。读正文和附件在有账户时仍可能访问 IMAP。手动同步、标记、草稿和已批准排队在此入口均禁用，真实写入需另行授权。既有受控 API 的写入和审批流程保留。本次没有配置真实宿主或验证其正式加载。
