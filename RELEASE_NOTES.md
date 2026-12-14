# Workbench 6.0.1 · Windows x64

从 5.05 升级时，请先暂停队列、核对未完成的投递并备份旧目录。下载 [Windows 6.0.1 安装向导（约 46 MiB）](https://raw.githubusercontent.com/WJY0413/overseas-marketing-workbench/00fe8e34b12e9789990977f414432b77dec28b26/Workbench-6.0.1-Windows-Setup.exe)，关闭旧版后运行。Windows 10 / 11 x64 需要 WebView2 和 .NET Framework 4.8。安装包未经代码签名，请核对校验值。尚未完成 Windows 真机窗口验收。

[单独安装 Skills](https://raw.githubusercontent.com/WJY0413/overseas-marketing-workbench/00fe8e34b12e9789990977f414432b77dec28b26/Workbench-6.0.1-Codex-Skills.zip) · [SHA-256 清单](https://raw.githubusercontent.com/WJY0413/overseas-marketing-workbench/00fe8e34b12e9789990977f414432b77dec28b26/Workbench-6.0.1-SHA256SUMS.txt) · [源码](https://github.com/WJY0413/overseas-marketing-workbench/tree/v6.0.1)

安装包 SHA-256 为 `9aff45f6895a3257257371a9c3496ad368df55dda4043a71a59df58f2302cb9c`。下载文件托管在本仓库的独立下载分支，使用固定提交链接。源码与配套工具共 318 项测试通过。安装和组件注册经过 Wine 兼容环境测试，完整界面尚未在 Windows 真机验证。

- 桌面程序自带 Python。单封邮件只读预览，保留批量选择、整条删除、审批和排期。启动前检查程序文件。
- 安装向导默认安装或更新 10 个 Codex Skills，先备份更改的同名目录到 Codex 目录下的 workbench-backups。可取消勾选。安装后重启 Codex，运行 `$workbench-first-run-check`。
- 可选的 `workbench-local` MCP 默认关闭。通过本机标准输入输出提供发送历史和队列状态的分组计数，无发送、编辑或任意查询接口。已有不同的同名配置不会被覆盖。不含运营者私有服务、客户数据或凭据。
- 6.0 用户请使用完整安装向导，沿用原程序和数据路径以及桌面快捷方式名称。核心更新无法安装新的桌面组件。本次不单独发布核心更新包。安装不启动调度器。卸载保留用户数据和 Codex 配置，移除可选服务可运行 `codex mcp remove workbench-local`。
- 5.05 数据不会自动迁入。全新桌面配置默认演练，已有桌面配置会继续使用原先发送模式。详见 FIRST_START.md。保留 [5.05 下载](https://github.com/WJY0413/overseas-marketing-workbench/releases/tag/v5.05)。

本次发布面向 Windows。Linux / dot 继续使用独立版本。


### 由本机 Codex 安装

请先核对 GitHub Release 资产的 SHA-256 和本机安装目标，关闭运行中的 Workbench。安装器支持 `/S` 静默安装主程序及 Skills，可加 `/MCP` 注册只读服务，或加 `/NOSKILLS` 跳过 Skills。退出码 2 表示配套组件未完整配置。安装后重启 Codex，运行 `codex mcp get workbench-local` 可检查已选服务。不需要手动修改用户配置。
