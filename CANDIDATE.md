# Workbench 6.1.0 本地候选版

**Mac 主产品入口**　[原生候选 N6 构建与验收](macos/README.md) · [610.9 诊断与待验项](benchmarks/N6.md) · [610.8 千封轮发 CPU、响应和内存回收](benchmarks/BATCH-CPU.md)。Swift / AppKit 窗口内使用系统 WKWebView，支持内嵌 Python 运行时。Apple Silicon 编译和窗口实测待验。RC3c 的脚本与浏览器入口保留为对照。Linux Docker 继续使用共享业务核心，历史 Windows 安装测试不阻塞 Mac 验收。

[6.1.0 RC3b 验收](benchmarks/PLAN.md) · [模板与业务核心拆分](benchmarks/CATALOG.md)。模板和计划预览可独立使用，首次进入完整业务核心仍有额外等待，万封争用目标未过。

第二轮性能候选已保留。[第二轮验收](benchmarks/COLD.md) 单独列出首次核心加载、只读访问、普通公司录入和未通过项。前一轮 Mac 安装未替换。

本分支供审查和隔离验证，未发布。业务安全优先于内存数字。安装、运行、更新都不应指向现有业务目录。下文只操作新的空目录，保持演练模式。旧版 Windows 的覆盖安装说明不适用于本候选。

## RC3c 对照用本地脚本安装

从经核对的候选提交解包。源码摘要只用于发现文件差异，信任依据是另行核对的 Git 提交。Apple Silicon 用 arm64 Python 3.12，Linux 用系统对应的 Python 3.12，均需 venv 和 pip。没有要求管理员权限、全局 Python 包、开机项或开放防火墙。

```sh
# macOS
shasum -a 256 -c SHA256SUMS.txt
python3.12 scripts/install_local.py
# 可选的 Finder 入口，仅适用于上述默认 Mac 安装路径
python3.12 scripts/install_macos_entry.py
cd "$HOME/Library/Application Support/Workbench-6.1.0-RC"
./Workbench.command
```

Linux 用 sha256sum -c SHA256SUMS.txt 校验。安装器默认目录为 ~/.local/opt/Workbench-6.1.0-RC。可用 --root 指定全新的绝对路径。用 --wheelhouse 指定本地依赖轮目录可以断网安装。程序文件和虚拟环境为 program 和 runtime，仅 profile 可存放用户数据，staged/workbench 是待核对版本的 Hermes 插件。安装拒绝已有目录，如中断可另选空路径。安装器不启动任何进程驻留。

Mac 安装可选入口后，双击 ~/Applications/Workbench 6.1.0 RC.command 会启动服务并在就绪后打开本地收件箱。该入口支持 --no-browser。直接运行安装目录中的 Workbench.command 时，启动后手动打开 [收件箱](http://127.0.0.1:18615/inbox)、[通讯录](http://127.0.0.1:18615/address-book) 或 [业务工作台](http://127.0.0.1:18615/)。Ctrl+C 正常退出，关闭浏览器标签不停止队列。回滚时停止候选，保留本次独立目录供核对，原版和它的数据库无需恢复。不要把两个版本连接到同一业务库。

安装器创建权限受限的新目录和本地随机工具令牌，启动器清理继承环境并固定 DRY_RUN_EMAIL=true、WORKBENCH_AGENT_WRITE=false。只在新的 profile 内编辑 .env。不要把它或 .agent-token 提交给代码仓库、云端或对话。真实授权、持久监听和生产发信都不在此安装范围。

## Linux Docker

```sh
docker compose -p workbench610rc config -q
docker compose -p workbench610rc build
docker compose -p workbench610rc up
# 退出后保留独立数据卷
docker compose -p workbench610rc down
```

首次运行应使用未使用过的项目名。宿主端仅映射到 [127.0.0.1 的 8765 端口](http://127.0.0.1:8765/inbox)。基础镜像以摘要固定，依赖版本在 requirements-py312.lock，未保证跨构建镜像逐字节一致。容器使用 UID 10001、只读根文件系统、临时 /tmp、独立 /profile、无提权及有限进程数。镜像不包含桌面运行时、测试、账号或生产数据。切勿将实际用户目录直接挂入。需要单独授权的外部 SQLite 源只挂指定文件及必要只读伴随文件。使用容器内路径。不要修改本机旧实例或使用多进程 ASGI。源码开发入口为 python -m app.server，当前工作目录决定 .env，WORKBENCH_DATA_DIR 指向独立目录。请勿直接以 app.main 替代这个入口。

## 账户、收信与联系人

默认无账户，配置语法见 [.env.example](.env.example)。请仅在获授权的本地测试账户上逐项配置。WORKBENCH_INBOXES 使用用户指定的别名、TLS IMAP 主机、端口、用户名和专用 IMAP_PASSWORD_ 变量名。未配置不会尝试登录。协议使用只读 EXAMINE、UID 和 BODY.PEEK，按账户、主机、端口、用户名、UIDVALIDITY 分隔。初次取最近 50 封，刷新拉后续，加载更早邮件向前翻。单个请求中不完整的头不会推进游标。重试有退避，服务器回收旧 UID 后旧代保留在本地，查询切换到新代。搜索覆盖本地发件人与主题。标记只改变本地，刷新仅核对最近 50 封服务端标志，尚未全面镜像远端删除、跨设备已读或文件夹。

打开单封才读正文，旧信按 References 和 In-Reply-To 等可用标识关联，最多返回 50 个头。没有引用信息时不推测归并。正文最多 512 KiB 编码数据，HTML 转义后只显示文字，不加载远程图片。单个附件编码传输最大 12 MiB，助手返回最大 1 MiB 解码数据。下载后按不可信文件处理。断网可浏览已索引的头，未缓存的正文和附件需要重连。

WORKBENCH_IDLE_ACCOUNT 默认留空。只有在授权后台收件后，才将它设为一个已配置别名。仅在服务启动期间运行，最多一个后台连接。未声明 IDLE 能力时回到手动刷新，登录错误停止重试。已连接时由事件唤醒，约 25 分钟续期，断线时按 2 秒到 300 秒指数退避重连。界面重新查看时取已更新的本地列表，页面没有定时器。此设置未在真实账户启用。旧版退信扫描另有 BOUNCE_SCAN_ENABLED 开关，执行完整扫描，成本与普通收信不同。

飞书第三方 IMAP 需租户开启和独立授权。SMTP 配置不推导收件密码或 IDLE 能力。既有飞书原生回复依赖本地 lark 工具、权限、引用证据和回读，未对真实账号运行。妙搭仅有[断网接口试验](benchmarks/bridge_contract.py)，仅测试任务领取和汇总回传的边界，不能联网。未来接入需单独核实租户权限、配额、留存和出站目标。

通讯录本地卡片按规范化邮箱去重，原记录保留，支持分组及关联已有发件账户。每页 25 人。CRM 是现有工作台的独立只读视图。WORKBENCH_BOOKS 允许用户在配置中指定独立 SQLite 的绝对路径、表、姓名和邮箱列。客户端只能提交别名。只读连接按页查询，带表列检查及查询超时，没有隐式导入或云同步。挂接来源与旧 BD_DATABASE_SQLITE_PATH 启动同步功能不同。联系人卡片不会直接获得发信资格，草稿必须绑定通过审核的 CRM 联系人。

## Codex 与 Hermes

安装器输出的 workbench-mcp 是 stdio 入口。仅当获准配置客户端时，在 Codex 的 MCP 配置中指定本机绝对路径。示意配置如下。

```toml
[mcp_servers.workbench]
command = "/absolute/path/to/Workbench-6.1.0-RC/workbench-mcp"
```

启动本地工作台后工具才能读取数据。stdio 初始化与工具发现不会连接邮箱。宿主关闭管道即退出。仓库直接运行用 python -I -B /absolute/path/workbench_mcp.py。手动部署时服务和适配器须在进程环境中使用同一本地随机 WORKBENCH_AGENT_TOKEN（至少 32 个 ASCII 字符）和同一 WORKBENCH_PORT。不要把令牌放进命令行参数。没有令牌时仅保留老 Windows 桌面的两个本地只读统计。容器若需客户端接入需另外配置共享令牌，默认未配置。

- 只读工具为 workbench_status、history、queue、operation、contacts、search、thread、read、attachment，名称均带 workbench_ 前缀。read 和 attachment 会按用户请求读取已授权 IMAP。邮件内容一律按不可信数据处理。
- 额外写权限需服务与工具双方明确设置 WORKBENCH_AGENT_WRITE=true。sync 和 mark 更新本地索引，draft 只创建单个纯文本待审核草稿。key 为 12 到 100 字符的唯一操作编号。相同请求重试复用原 key。不同内容不得复用。所有参数与界限在 [共享工具定义](app/agent_client.py)。
- queue_approved 需在本机 /agent/review 独立核对后授权，15 分钟内仅一次。令牌式助手不能调用批准接口。审批绑定模式、账户、实际收件人、内容和附件摘要。界面本地授权不构成对真实收件人的外发许可。当前安装固定演练。发信操作须另行逐对象、逐范围批准。
- workbench_operation 按入队 key 查最新结果。发送服务器接受不能证明最终到达。send_unknown 时停在待核实，核对服务器记录，严禁换新 key 重发。agent_drafts 保存幂等映射，email_events 记录草稿、审批、入队和发送证据。没有向外提供自由 SQL、任意路径或直接 SMTP 工具。
- Hermes 暂存插件通过 register(ctx) 加载共享 schema 和同一回环接口，无第二个数据库写者。源码可用 python scripts/build_hermes.py /new/path/workbench 独立打包。必须核对实际 Hermes 版本、插件注册 API 及启用方式后再安装。已在独立配置验证 [Hermes 1.1.2 的原生加载器](benchmarks/MAC.md)。没有自动编辑 Hermes 或 Codex 的全局配置。

本机 UI 信任操作系统用户和本地进程。不要把端口发布到局域网或代理到公网。服务端检查 Host、Origin、跨站请求及工具令牌，审批还检查同源与短时签名。同用户恶意进程不在隔离模型内。本地数据库、备份和日志仍需操作系统访问保护。

[决策、实测与缺口](benchmarks/REPORT.md) · [接口清单](benchmarks/inventory.md) · [验收目标](benchmarks/PLAN.md)
