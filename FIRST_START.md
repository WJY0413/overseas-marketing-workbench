# Workbench 6.1.0 · 本地邮箱与业务工作台候选版

请先看 [隔离安装和操作指南](CANDIDATE.md)、[基准与验收报告](benchmarks/REPORT.md) 和 [兼容清单](benchmarks/inventory.md)。候选新增收件箱、可选 IMAP IDLE、轻量通讯录、Codex stdio MCP、Hermes 插件及按事件驱动的队列。默认演练，禁止对生产目录覆盖安装。Linux Docker 和 macOS 源码入口共用同一核心。

下文保留旧版 Windows 历史说明，不是本候选的安装步骤。

---

# Workbench 6.0.5 首次启动与升级

Windows 下点窗口 × 或选择「工作台 → 收起到系统托盘」，窗口从任务栏消失，已安排的发信继续执行。单击通知区域的 W 图标、右键选择「打开 Workbench」或再次启动快捷方式可恢复窗口。图标可能位于任务栏的 ∧ 菜单内。右键选择「退出 Workbench」才会停止程序和调度。安装更新前请从托盘退出。

手动双击快捷方式正常显示窗口。自动化启动时，仅为启动进程设置环境变量 `WORKBENCH_START_IN_TRAY=1`，再运行 Workbench.exe。静默启动跳过启动提示并隐藏窗口，重复静默启动不会激活已有窗口。请勿设置为用户或系统环境变量。

## 新装桌面版

1. 先关闭旧版。桌面程序只监听本机，优先使用 8001，冲突时自动选择空闲端口。可在数据目录的 desktop.url.txt 查看运行地址。切勿让两套程序同时调度同一数据库。
2. 运行 Windows 安装程序，选择 Skills 和可选的只读 MCP。重启 Codex，从桌面打开 Workbench 6.0。程序未签名或公证，系统可能拒绝启动。请勿关闭系统安全保护。
3. 确认显示 6.0.5 和演练模式。先核对发件人、时区、模板和签名，再让 AI 导入。点击单封预览可以核对收件人、抄送、正文及附件清单。需要改内容时由后端重新生成草稿。
4. 在「工作台 → 打开数据目录」查看本机文件。安装包不含个人数据库。退出后调度会停止，计划发送时请保持程序运行。

| 平台 | 数据目录 |
| --- | --- |
| Windows | `%LOCALAPPDATA%\Workbench` |
| macOS | `~/Library/Application Support/Workbench` |

若窗口没有打开，先确认旧进程已停止，检查此目录的 `desktop.log`。Windows 需 WebView2 和 .NET Framework 4.8。Mac 建议 macOS 12.3 以上及 Safari 15.4 或更新的系统 WebKit。

## 从 5.x 迁到桌面版

桌面版默认使用独立目录，不会搜索、移动或删除旧库。首次打开出现空名单时请先核对数据目录。旧版启动脚本的升级方式见下节。

1. 暂停原有任务，确认没有邮件正在投递，核验结果不明的记录。关闭两边程序，完整备份旧目录和外部数据库、附件、报告。若桌面版已有数据，先单独备份，切勿合并或覆盖两个库。
2. 对默认目录安装，向空白的桌面数据目录复制旧版 `.env` 和完整 `data/`，包括隐藏的 `.secret_key`。不复制旧程序、虚拟环境、版本标记。旧密钥用于解密保存的邮箱凭据。
3. 在首次启动前确认复制后的 `.env` 使用 `DRY_RUN_EMAIL=true`，检查 `WORKBENCH_DATA_DIR`、`DATABASE_URL`、LinkedIn 路径和其他绝对路径。若配置了外部库或附件，先让路径指向已核对的迁移副本，避免误用原库。系统环境变量也可能覆盖配置。
4. 在演练模式核对联系人、模板、发件人、历史记录、附件和队列。旧队列可能需要重新复核。确认唯一使用的版本后再决定是否恢复真实发送。

## Windows 原地更新源码版

若希望继续使用原目录和 `start.cmd`，只使用完整解压的 `Workbench-6.0.5-Source.zip`。备份原目录和数据库，关闭旧版后，从新源码目录预览以下命令。

```powershell
powershell -NoProfile -File .\scripts\update_existing_workbench.ps1 -TargetRoot "<existing-workbench-root>"
```

核对源目录、目标目录和端口后在同一命令末尾加 `-Apply`。脚本保留 `.env`、`.venv` 和 `data/`，备份被替换的程序文件到 `code_backups/`。已有的真实发送配置也会保留，重新启动前请核对发送模式。请勿将此脚本用于桌面版或核心更新包。

## Windows 源码版首次配置

### Python 自动配置

- 双击 `start.cmd`：自动读取本机 PATH、Python Launcher、注册表及常见安装目录，首次配置优先使用较新的稳定版 CPython 3.11+，自动创建 `.venv` 并安装依赖。本次源码回归使用 Python 3.12，3.14 使用对应依赖版本，未来版本仍取决于依赖兼容性。
- 没有可用 Python 时，启动器会显示 python.org 官方最新版稳定安装包，输入 `y` 后下载、验证发布者签名、为当前用户安装并继续配置。无需手工设置 PATH。
- 想主动安装最新版：双击 `install_python.cmd`。使用官方下载，不包含 Python 安装文件，首次配置需要联网。仅下载正式稳定版，不选预览版。
- 已有可用 `.venv` 会复用；更换 Python 时原环境保存为 `.venv.previous-*`。依赖文件改变会自动重新安装依赖。备份环境不进入分享包。
- 自定义 Python 路径：在此目录执行 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/setup_python.ps1 -PythonPath "C:\你的目录\python.exe"`。
- 只检测、不安装：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/setup_python.ps1 -Mode Detect`。

只做四件事：确认唯一版本、安装 Skills、配置一个发件邮箱、保存邮件签名。

1. 双击 `install_skills.cmd`，安装或原目录更新随包的 10 个 Skills。
2. 重启 Codex，然后发送：

   `请使用 $workbench-first-run-check 检查并完成海外营销 Workbench 首次配置。`

3. 检查结果为 `new` 时，双击 `start.cmd` 创建本地环境。
4. 检查结果为 `upgrade` 时，不要再启动解压目录；先关闭唯一旧版本并确认其本地端口停止监听，再让 Codex 预览并使用 `scripts/update_existing_workbench.ps1` 原地更新。若端口仍在监听，脚本会在复制任何文件前停止。
5. 检查结果为 `blocked` 时，多个安装目录需先指定唯一主版本。同版本程序文件有差异时，先核对安装包来源并备份本地定制。系统不会自动删除、合并或启动多个副本。
6. 在页面中启用至少一个 SMTP 发件邮箱，并在 `Settings` 保存、预览邮件签名。

内部种子包首次启动时只会写入永久邮箱级抑制和已确认客户域名级 NO-GO；不会创建 NO-GO 公司，也不会覆盖已有 CRM、联系人、发送记录或发件邮箱配置。对外干净包不含此种子数据。

达到以下状态即可结束首次配置：

```text
WORKBENCH_SETUP: READY
安装模式: new / current
运行环境: PASS
发送邮箱: PASS
邮件签名: PASS
Skills: PASS
```

首次配置不导入客户、不创建队列、不扫描退信，也不发送测试邮件。实际发送仍需单独确认。

## LinkedIn 工作流

1. `$linkedin-mining-v3`：采集已提供的 LinkedIn People 搜索结果。
2. `$linkedin-greeting-workflow`：用户明确指定原始库和 Workbench LinkedIn 主库路径后，解析、生成草稿，并将可用草稿显式导入主库作为待建联联系人。
