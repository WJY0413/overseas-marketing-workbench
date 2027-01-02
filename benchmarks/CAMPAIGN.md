# 6.1.0 N4 · 四邮箱轮发与图片复用

[610.7 源码 df833ad59b4429c410c2e4ea3399771187004635](https://github.com/WJY0413/overseas-marketing-workbench/tree/df833ad59b4429c410c2e4ea3399771187004635) · [610.5 对照 945c29c64c828aef5b8067678e6701788187fa17](https://github.com/WJY0413/overseas-marketing-workbench/tree/945c29c64c828aef5b8067678e6701788187fa17) · [逐次记录和日志](results/campaign/)

在 Linux x86_64 上运行原生包的 Python 业务代码，Python 3.12.14，4 核配额、16 GiB，WebKit 26.5。复用合成 SQLite 初始库，四个模拟账户各 250 封、每人一封、每封 97 个英文词、独立开场白和同一张 77,759 B PNG。伦敦时间 09:30–11:30、14:00–16:30，含周末，每账户每日最多 30 封，所有账户共享 180–600 秒随机间隔，种子 61051000。两个版本各一次，抽样次数变化会改变后续随机序列。比较每个版本相对自身排期的偏差。

## 排期与逐封核验

|指标|610.5|610.7|
|---|---:|---:|
|计划覆盖自然日|24|24|
|本地模拟接收覆盖自然日|35|24|
|晚于计划的邮件|347|0|
|因间隔被挪到队尾的次数|1,397|0|
|实际序号和计划不同|999|0|
|相邻两封来自相同邮箱|106|0|
|计划第 2 封的实际顺序|738|2|
|单邮箱单日峰值|19|12|

旧版排期和执行分别抽取随机间隔，到点后可能因第二次抽得更长而移到队尾。新邮件在入队时抽一次，记录到受发送快照校验的字段。实际执行同时遵守当前最小间隔、全局上次发送或未决尝试、本地时段及日上限。间隔不足时保留位置，调度线程按剩余时间等待。旧队列无此字段时保留原计划并遵守当前下限，不自动修复历史错序。模拟上封回执晚 2 秒并重启会话后，队首多等 2 秒才允许发出。

WebKit 打开计划页，HTTP 提交 1,000 人、分 20 批生成、一次提交轮发，完整核对名单后才推进虚拟时钟。应用子进程替换 SMTP_SSL，其他 SMTP、外连、DNS 和子进程被拦截，只有假 IMAP 回环例外。解析 1,000 份 MIME，核对收件人、主题、公司、问候语、个性化句子、纯文本与 HTML、CID 和图片摘要、活动记录及数据库一致性。两版均无漏发、重发、串图或外发。610.7 另收取 50 个合成信头，原页显示，读取模拟回复并手动标记。子进程测试结束后主动终止，退出记录为 -15，外层脚本及审计退出 0。虚拟时钟不计网络传输、休眠和真实回执时长，零排期偏差仅适用于此夹具。

## 图片和资源

相同图片在 1,000 份新草稿中只存一份二进制，模板原文另存。预览和发送按当前草稿读取、校验摘要，发送后在队列排空时回收无引用图片，批量删除时同样检查。实测排空后图片表为 0 行。每封邮件独立携带所需图片，同一封重复位置共用一个 MIME 部件。外部链接和普通附件不参与复用，跨邮件网络流量仍会产生。旧资料的原有内嵌图片不做全库重写。回退须使用旧版独立目录，见 [Mac 说明](../macos/README.md)。

|同一阶段的 Linux 观测|610.5|610.7|
|---|---:|---:|
|初始 SQLite 及同名辅助文件 MiB|33.29|33.31|
|排入 1,000 封后 MiB|141.35|40.06|
|结束时 MiB|141.35|41.35|
|服务进程峰值 RSS MiB|184.50|95.08|
|结束时服务 RSS / PSS MiB|93.36 / 89.30|95.08 / 88.98|
|结束时 WebKit 进程树 RSS 合计 / PSS 合计 MiB|419.58 / 320.57|446.03 / 343.70|
|生成 / 入队墙钟秒|58.03 / 98.48|78.37 / 140.07|
|虚拟调度及写出模拟邮件的墙钟秒|296.79|177.45|
|从生成至全部写出墙钟秒|453.48|396.04|

本轮和其他隔离回归有并发，生成和入队实测更慢，未控制系统竞争，无法归因。单轮时间不支持稳定加速结论。浏览器 RSS 合计会重复计算共享页。上述均不代表 macOS 整机 physical footprint。

[另一次混合样本](results/campaign/mixed.json) 逐封执行草稿图片存储、预览还原、实际邮件组装和模拟接收端 MIME 解码，未走第二次完整排期。300 封共享、200 封分组、200 封独有、200 封多图、98 封无图、2 封大图。1,502 个图片位置，1,302 个 MIME 图片部件，408 份不同的图片。按解码后的字节计算，121,843,620 B 降至 37,569,518 B，减少 69.17%，未计 SQLite 页和模板。最大 PNG 3,147,060 B，最大完整邮件 4,308,795 B。单张文件选择上限由 1.5 MiB 调整为 5 MiB，超过 1.5 MiB 提醒编码膨胀。未验证所有格式组合、5 MiB 边界、上千张独有大图的持续吞吐或真实邮箱接收上限。

## 复核

```sh
sha256sum --check --quiet SHA256SUMS.txt
python -I benchmarks/campaign/check.py
python -B -m unittest -v benchmarks.test_campaign_dataset
python -B -m benchmarks.campaign_images
python -B -m unittest discover -s scripts -p 'test_*.py' -v
python -B -m unittest -v scripts.test_template_editor scripts.test_queue_safety.QueueSafetyTests.test_campaign_large_image_through_queue
WORKBENCH_TEST_WEBKIT=1 python -B -m unittest scripts.test_template_editor -k test_large_png -v
# 可选，在已有锁定运行依赖、psutil、Playwright 和 WebKit 的独立 Linux 环境重建合成样本
sh benchmarks/campaign/run.sh
```

首两条离线复核清单及逐封时序。其余命令使用隔离的临时 HOME 和 WORKBENCH_DATA_DIR、DRY_RUN_EMAIL=true、BOUNCE_SCAN_ENABLED=false，无真实账户或 .env。原始运行目录在 /workspace/trial1000/run02 和 /workspace/n4/compare/run01。仅保存合成摘要、去地址逐封时间、事件和测试日志，原始文件散列见各版本 raw.json。仓内重放脚本将机器路径改为临时目录、重建合成种子、用假服务器子类注入同一回复。种子生成已单测，仓内 audit.py 重读本轮原始文件所得 audit.json、mail-check.csv 和 days.csv 逐字节一致。未重复跑重整后的整套脚本。

业务核心对照使用 /workspace/n4/payload2。之后修订编辑器上限，最终 /workspace/n4/payload3 与之在 app 下仅 templates/templates.html 不同，31 个锁定依赖完成资源包校验。全量发现运行时有 351 项，350 通过，仅跳过历史 PowerShell 安装项。编辑器修改后另跑最终 8 项和 WebKit 插图检查，数据集另 3 项通过，不累计重复测试。WebKit 初次测试脚本出现本地模块重名，修正后发现浏览器离线模拟会拦截本地 FileReader，连 77,033 B 图片也失败。改为拦截外部请求、允许本地 blob，成功核对大图和超限拒绝。模板保存到大图模拟发送单独通过。未覆盖真实 Mac 安装、WKWebView 系统文件选择器、Safari、真实收发、用户迁移库或此版 Docker 部署。分支供审查，未发布。
