# Workbench 6.0.4 Windows 一致性检查版

仅用于 Windows 10 / 11 x64。安装向导写入当前用户的程序目录，创建桌面和开始菜单快捷方式。安装时不启动工作台。重新安装时保留已有程序目录的副本。卸载按打包清单移除程序，不删除数据目录。

## 检查范围

原生启动器先检查 desktop.py 和 app.sha256。Python 入口在加载工作台之前核验清单列出的程序文件，并检查 app/ 与 templates/ 是否多出文件。更新包从通过 GitHub 摘要校验的原始内容生成清单，每次启用该核心时复查。业务数据、用户配置和备份不在范围内。

检查用于识别同事误改、损坏或缺少的文件。它不限制复制，不提供独立的发行签名，也不能阻止有权限替换整个程序的人。保持现有 MIT 许可。使用原版 ZIP 内的程序启动不会增加这套检查。

## 构建

在干净目录准备原始 6.0 Windows x64 运行包，并将解压出的 Workbench-6.0 文件夹作为本目录的 payload/。在本目录执行以下命令，运行环境为 Linux、Python 3.12、Zig 0.13.0、pefile 和 NSIS 3.11。确保 zig 和 makensis 在 PATH 中。最终安装程序写入 setup/。不要在用户安装目录重新生成清单。

```sh
cp -r ../app ../templates ../skills ../VERSION ../desktop.py ../desktop_updates.py ../codex_tools.py ../workbench_mcp.py ../README.md ../FIRST_START.md ../RELEASE_NOTES.md payload/
# 可选，在生成校验清单前使用 CPython 3.14 预编译常用框架。
python3.14 -B precompile.py payload
python -B make_manifest.py payload
sh native/build.sh payload/app.sha256
cp native/Workbench.exe payload/
python -B native/test_launcher.py payload
(cd setup && makensis -INPUTCHARSET UTF8 setup.nsi)
```

原生启动器模拟测试另需 unicorn。Python 测试从仓库根目录执行 `python -B -m unittest discover -s scripts -p 'test_desktop*.py'`。在 Windows 上还需测试实际安装、窗口加载和退出。程序使用 WebView2 与 .NET Framework 4.8。
