# Apple Silicon 原生验收

公开候选提交 82a22c3，应用代码 a2cfd01。macOS 27.0，Apple M6，16 GiB，arm64 Python 3.12.16，12 个可见 CPU。安装目录和测试目录均为全新目录。临时检出只包含公开源代码。31 个锁定的二进制依赖离线安装成功，pip check 通过。服务固定演练，未启用代理写入或后台监听。签名、开发者公证、开机项和生产升级均不在此次安装内。

## 同机测量

沿用 [测量方法](REPORT.md)。基线和候选均为 1,000 个合成公司及联系人、100 份草稿、一个合成发件账户。五轮各页首次一次、重复十次。不清操作系统缓存。两版在同机分时运行，后台下载测试依赖等其他活动可能引入噪声。Darwin 不允许通过 task_for_pid 读取私有内存，驱动只取普通 RSS。PSS 缺失，无系统权限变更。调度切换计数不能换算成硬件唤醒或能耗。

|服务端项目|[6.0.5](results/mac-605.json)|[6.1.0](results/mac-610.json)|
|---|---:|---:|
|空闲 RSS，MiB|78.4|29.6|
|空闲线程|7|1|
|12 秒 CPU 增量，ms|46.247|0.000|
|12 秒上下文切换增量|305|0|
|ready P50 / P95，ms|283 / 550|118 / 132|
|启动加首页 P50 / P95，ms|315 / 614|142 / 160|
|首次 CRM P50 / P95，ms|9 / 9|247 / 306|
|重复 CRM P50 / P95，ms|2.4 / 2.8|3.6 / 14.2|
|全部业务页访问后 RSS，MiB|89.3|82.2|

空闲 RSS 减少约 62.3%，完整业务访问后约减少 8.0%。首次收件箱 HTTP 为 8.3 / 10.4 ms，重复为 0.6 / 0.8 ms。首次通讯录为 5.0 / 6.2 ms，重复为 2.1 / 3.1 ms。原生就绪与首次邮件页面达标，CRM 首次延迟存在回退。

[单账户 50 封未同步邮件](results/mac-idle.json) 从服务启动到本地可查，手动约 142 ms，启用 IMAP IDLE 约 175 ms。12 秒服务 CPU 增量分别为 0.186 和 0.202 ms，上下文切换 4 和 1。第 51 封到可查，手动立即刷新约 16 ms，IDLE 约 115 ms，包含 100 ms 合并等待。后者复用单一连接。测试仅限回环假 IMAP，不代表飞书账号支持 IDLE。

[Chrome 159 流程](results/mac-mail.json) 用独立无界面配置。点击到 50 个信头可见约 593 ms，断线补齐 4 封约 14 ms。正文和附件分别按需获取，代际切换、重放、未读和通讯录通过。stdio 初始化约 17.7 ms，助手进程 RSS 20.0 MiB，累计 CPU 26.6 ms。该 JSON 中 plugin 字段是夹具宿主，以下另列真实 Hermes。

## 安装与互操作

- [实装入口](results/mac-install.json) 首次就绪约 443 ms。Finder 启动器另以 --no-browser 核对版本、空收件箱与正常退出。未替用户打开图形窗口。未启动 Docker Desktop，Docker 运行证据来自 Linux。
- 实际 Codex CLI 0.180.0 以临时配置识别 stdio 入口。对已安装的 workbench-mcp 调用 initialize、tools/list、workbench_status，确认只读 9 项，演练开启，未配置账户。全局客户端配置未改动。
- Hermes 的 get_version_info() 回报 1.1.2，源码 d8778557。通过该版本实际 PluginManager、PluginContext 和工具注册表，在临时 HERMES_HOME 下用临时插件加载 13 项完整接口，另以默认权限加载 9 项并成功读取已安装服务的空白状态。只读加载约 33.6 ms，CPU 23.1 ms，宿主峰值 RSS 增量约 8.9 MiB，首个状态调用 176 ms，单次读数不能代表持续增量。没有编辑现有 Hermes 目录、启用个人代理或对外发信。
- [合成迁移](results/mac-upgrade.json) 双次重启、SQLite 完整性和八表内容逐行核对通过。单独运行丢失最后 250 的 STARTTLS 用例成功。测试进入待核验态，没有实际传输到外部。

## 大样本与回归

[一万封本地邮件和一万张联系人卡片](results/mac-large.json) 的 20 次冷进程到列表可操作 P50 / P95 为 113 / 131 ms，100 次收件与通讯录导航为 33.3 / 34.7 ms。四个并发读取者的 200 次请求为 7.6 / 16.0 ms。回收后堆增加 128,400 字节。静置 60 秒没有新增页面请求，服务 CPU 增量 0.862 ms。测试已预先启动无界面 Chrome，不含用户冷开完整浏览器、下载真实附件或外部网络的时间。此组不可作为 Safari 或 VoiceOver 验收。

Mac 初跑缺少 Chromium 命令，跳过 14 项。软链接方式启动该浏览器失败，后在临时 PATH 用同名脚本 exec 实际 Chrome 二进制。3 个模板测试沿用非 Mac 行首、行末、撤销和重做按键，出现“右左”而非预期的“左右”。仅将 Darwin 分支切换到平台快捷键，保留全部正文和图片断言。最终 314 项耗时 19.210 秒，313 项通过，唯一跳过为缺少 PowerShell 的 Windows 安装集成。没有将此结果记为 Windows、Safari、VoiceOver 或真实企业账户的验收。

本地复测可在专用临时 bin 目录建立名为 chromium 的包装脚本，以 exec 调用 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome 并原样转发参数。仅在运行测试的子进程内将该目录放入 PATH，不创建系统级软链接。其余步骤见 [重跑指引](REPRODUCE.md)。
