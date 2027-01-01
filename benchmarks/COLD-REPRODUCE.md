# 冷路径验收复跑

这组测试只使用空目录和生成的样本。原版与新版本分开检出，绝不把已使用的配置或外部客户库当测试目录。约定 before 为 7b9a3ad，after 的运行代码固定在 cbd50b2，当前文档提交另有校验脚本。仅需查验现有结果时，从仓库根目录运行以下命令。

```sh
python3 -I benchmarks/verify_cold.py
```

离线脚本只用标准库，独立读取原始数组重算最近秩、分母、AB/BA 顺序、空闲窗口和业务模块激活位置。输出的 targets 单独列示达标情况。脚本用断言拒绝缺失、重复分母或汇总不一致，不把未达标样本静默丢弃。独立审查人仍应抽查原始请求、隔离范围和运行环境。

## 复现准备

按[原有环境说明](REPRODUCE.md)准备 Python 3.12 的独立驱动、psutil、Playwright 和项目锁定依赖。程序环境沿用同一份 6.1.0 锁文件。下面的 driver、app 和 CHROMIUM 均为绝对路径。只在独立测试检出内执行。缓存由各自安装包生成，不能复制到另一台机器上作为结果。无需启动系统浏览器或登录。

```sh
set -eu
umask 077
lab=$(mktemp -d)
git worktree add --detach "$lab/before" 7b9a3ad9b17361ea5642891f1359d4f0a1e2799d
git worktree add --detach "$lab/after" cbd50b2a4973de09966a77ff020f5ba5a29e1bf4
mkdir "$lab/home"
export HOME="$lab/home" DRY_RUN_EMAIL=true WORKBENCH_DATA_DIR="$lab/home/data"
(cd "$lab/after" && "$app" -m app.views)
"$driver" benchmarks/compare_crm.py "$lab/before" "$lab/after" --python "$app"
(cd "$lab/after" && "$app" -m unittest discover -s scripts -p 'test_*.py' -v)
```

原 RC 没有模板编译步骤。新版本安装器和 Dockerfile 将固定界面的 Jinja 字节码写入应用程序目录下的 __pycache__/views。直接检出后执行上面的构建命令才能复现实装。未编译的源码模式仍可运行。构建不能使用客户上传的邮件模板。服务端缓存未命中时只在进程内编译，无运行时落盘。

## 串行测量

先停止同一云实例中的其他压力测试，再单独运行。下列 trace 组在应用进程内包裹导入、线程池、模板和 SQLite 调用，会扰动耗时。主基准和交错组不加载这些探针。probe 的 checked_frame 含 Playwright 检查、展开公司和两次绘制帧回调。worker 是向 AnyIO 提交任务到进入工作线程的累积等待，SQL 仅统计 execute 调用，读取和组装包含在投影耗时内。多个区段有嵌套，不可直接相加。该轮没有独立内核 TCP 排队探针。

```sh
for v in before after; do
  "$driver" benchmarks/trace_cold.py "$lab/$v" --python "$app" --browser "$CHROMIUM" >"$lab/trace-$v.json"
  "$driver" benchmarks/measure.py "$lab/$v" --python "$app" --browser "$CHROMIUM" >"$lab/linux-$v.json"
  (cd "$lab/$v" && "$driver" benchmarks/large_inbox.py "$app" "$CHROMIUM") >"$lab/large-$v.json"
done
"$driver" benchmarks/paired_inbox.py "$lab/before" "$lab/after" --python "$app" --browser "$CHROMIUM" >"$lab/pairs.json"
"$driver" benchmarks/keyboard_views.py --python "$app" --browser "$CHROMIUM"
WB_WIRE=1 "$driver" benchmarks/mail_flow.py "$app" "$CHROMIUM"
"$driver" benchmarks/idle_pair.py "$app"
```

Linux Docker 在两个检出目录分别以其 Dockerfile 构建，复用[容器驱动方法](REPRODUCE.md)以 network none 运行。两镜像运行同一个测量驱动。只读程序目录、默认 CMD、空 profile 额外单独验收。Docker 当前使用的环境变量不授予经营数据访问权。只有临时演练数据，没有映射主机邮箱或生产卷。

## Mac 待验

在 Apple Silicon 独立测试目录复用上面的两个检出和原生 arm64 Python。只复测本地服务时，测量驱动可以完全省略 --browser。Darwin 输出中 RSS 与 PSS 须区分，缺失 PSS 保留空值。不要调用原有安装入口、修改原 profile、全局客户端、系统网络、辅助权限或显示设置。Safari 与 VoiceOver 需在适合前台测试的时段另行验证，尤其是邮件列表未读提示、键盘焦点返回、200% 缩放和公司展开后的嵌套联系人。Linux 上的 WebKit 结果不能替代这些验收。
