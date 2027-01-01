"""Workbench 6 桌面入口。程序只读，配置、用户数据与已验证的升级包分开保存。"""
from __future__ import annotations

from contextlib import closing, contextmanager
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
from threading import Event, Lock, Thread
import time

BUNDLED = Path(__file__).resolve().parent
HOST, PORT = "127.0.0.1", 8001
URL = f"http://{HOST}:{PORT}"


MANIFEST = "app.sha256"
START_IN_TRAY = sys.platform == "win32" and os.environ.get("WORKBENCH_START_IN_TRAY") == "1"


class ProgramChanged(RuntimeError):
    """Stop before importing an edited core or starting the scheduler."""


def program_files(root: Path):
    # 只枚举发布的代码和资源。数据库、登录凭据和业务文件从不参与校验。
    for name in ("VERSION", "requirements.txt", ".env.example", "desktop.py", "desktop_updates.py", "codex_tools.py", "workbench_mcp.py",
                 "runtime/pythonw.exe", "runtime/python314._pth", "runtime/python314.dll", "runtime/python314.zip"):
        if (root / name).is_file():
            yield root / name
    for name in ("app", "templates", "skills"):
        for path in (root / name).rglob("*"):
            if path.is_file() and path.name.lower() not in ("desktop.ini", "thumbs.db", ".ds_store"):
                yield path


def verify_program(root: Path) -> None:
    """Compare exact files against the installer or download manifest, without running app code."""
    current = root / MANIFEST
    try:
        expected = {}
        for line in current.read_text(encoding="utf-8").splitlines():
            digest, name = line.split("  ", 1)
            expected[name] = digest
        if not {"VERSION", "app/main.py"} <= expected.keys():
            raise ValueError("清单不完整")
        for current in program_files(root):
            name = current.relative_to(root).as_posix()
            with current.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected.pop(name, None):
                    raise ProgramChanged(f"程序文件与发布版本不一致：{current}")
        if expected:
            raise ProgramChanged(f"缺少程序文件：{root / next(iter(expected))}")
    except (OSError, ValueError) as exc:
        raise ProgramChanged(f"无法校验程序文件：{current}") from exc


def user_folder() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Workbench"
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "Workbench"


def prepare(home: Path) -> None:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chdir(home)
    if not Path(".env").exists():
        shutil.copyfile(BUNDLED / ".env.example", ".env")
    if sys.platform == "darwin" and "SSL_CERT_FILE" not in os.environ:
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()


def write_marker(file: Path, version: str) -> None:
    tmp = file.with_suffix(".tmp")
    tmp.write_text(version, encoding="ascii")
    tmp.replace(file)


def select_core(home: Path) -> tuple[Path, bool]:
    """启动确认前不覆盖 active。更新的首次启动失败，下次仍使用先前版本。"""
    if not (home / "active").exists() and not (home / "pending").exists():
        return BUNDLED, False
    from desktop_updates import version_key
    current = version_key((BUNDLED / "VERSION").read_text().strip())
    core = BUNDLED
    for key in ("active", "pending"):
        marker = home / key
        if not marker.exists():
            continue
        try:
            value = marker.read_text(encoding="ascii").strip()
            if key == "pending":
                marker.unlink()
            parsed = version_key(value)
            if parsed[0] != current[0] or parsed <= current:
                continue
            directory = home / "versions" / value
            # 更新文件在下载后仍可能被编辑。先校验，再将它加入模块查找路径。
            if (BUNDLED / MANIFEST).is_file():
                verify_program(directory)
            if (directory / "VERSION").read_text().strip() != value or not (directory / "app/__init__.py").is_file():
                raise ValueError("更新目录不完整")
        except (OSError, ValueError):
            logging.warning("忽略无效的版本标记 %s", key, exc_info=True)
            continue
        core, current = directory, parsed
        if key == "pending":
            return core, True
    return core, False


def backup_before_update(home: Path, version: str) -> None:
    """在新版本建表、迁移或启动调度器之前，使用 SQLite 的在线备份包含 WAL。"""
    from app.config import get_settings
    from sqlalchemy.engine import make_url
    settings = get_settings()
    db = make_url(settings.resolved_database_url)
    if db.get_backend_name() != "sqlite" or not db.database or db.database == ":memory:":
        raise ValueError("此数据库需要由管理员手动备份和升级。")
    target = home / "backups" / (time.strftime("%Y%m%d-%H%M%S") + "-before-" + version)
    target.mkdir(mode=0o700, parents=True)
    for path in (home / ".env", settings.data_dir / ".secret_key"):
        if path.is_file():
            shutil.copy2(path, target / path.name)
    for path, output in ((Path(db.database), "workbench.db"), (settings.linkedin_master_path, "linkedin_people_master.sqlite")):
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as src, \
                    closing(sqlite3.connect(target / output)) as dst:
                src.backup(dst)


@contextmanager
def local_server(listener: socket.socket):
    import uvicorn
    from app.main import app
    from app.server import LocalServer
    from starlette.responses import PlainTextResponse

    app.state.desktop = True

    @app.middleware("http")
    async def local_only(request, call_next):
        # 桌面表单仅接受本机页面。保留本机 AI 工具无 Origin 的请求。
        if request.headers.get("host") not in {f"{HOST}:{PORT}", f"localhost:{PORT}"}:
            return PlainTextResponse("Local Workbench only", 403)
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD") and origin and origin not in (URL, f"http://localhost:{PORT}"):
            return PlainTextResponse("Local Workbench only", 403)
        return await call_next(request)

    server = LocalServer(uvicorn.Config(app, host=HOST, port=PORT, log_config=None, access_log=False, date_header=False, ws="none"))
    thread = Thread(target=server.run, kwargs={"sockets": [listener]})
    thread.start()
    try:
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError("工作台服务启动失败，请检查 desktop.log。")
            time.sleep(0.01)
        yield
    finally:
        server.request_exit()
        thread.join()


def _startup_notice(done: Event) -> None:
    """The temporary window owns its message loop and never takes keyboard focus."""
    import ctypes
    from ctypes import wintypes

    user = ctypes.WinDLL("user32")
    create = user.CreateWindowExW
    create.restype = wintypes.HWND
    user.LoadImageW.restype = wintypes.HANDLE
    x = (user.GetSystemMetrics(0) - 300) // 2
    y = (user.GetSystemMetrics(1) - 112) // 2
    # WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, WS_POPUP | WS_BORDER | WS_DISABLED
    panel = wintypes.HWND(create(0x08000080, "STATIC", "", 0x88800000,
                                 x, y, 300, 112, None, None, None, None))
    if not panel:
        return
    icon = None
    try:
        path = str(BUNDLED / "app/static/workbench.ico")
        icon = wintypes.HANDLE(user.LoadImageW(None, path, 1, 48, 48, 0x10))
        if icon:
            logo = wintypes.HWND(create(0, "STATIC", "", 0x50000003, 125, 13, 48, 48,
                                        panel, None, None, None))
            user.SendMessageW(logo, 0x0170, icon, 0)  # STM_SETICON
        # 非中文 Windows 可能未安装中文字体。
        chinese = (ctypes.WinDLL("kernel32").GetUserDefaultUILanguage() & 0x3ff) == 4
        title = "Workbench  正在启动…" if chinese else "Starting Workbench..."
        label = wintypes.HWND(create(0, "STATIC", title, 0x50000001,
                                     0, 73 if icon else 44, 298, 28, panel, None, None, None))
        gdi = ctypes.WinDLL("gdi32")
        gdi.GetStockObject.restype = wintypes.HANDLE
        user.SendMessageW(label, 0x0030, wintypes.HANDLE(gdi.GetStockObject(17)), 0)
        if not done.is_set():
            user.ShowWindow(panel, 4)  # SW_SHOWNOACTIVATE
        msg = wintypes.MSG()
        while not done.wait(0.03):
            while user.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user.DispatchMessageW(ctypes.byref(msg))
    finally:
        user.DestroyWindow(panel)
        if icon:
            user.DestroyIcon(icon)


def sync_window_mode(window) -> None:
    """Read the current native state on the UI thread, including rapid restore/maximize."""
    from System import Action
    from System.Windows.Forms import FormWindowState

    form = window.native
    if not form or form.IsDisposed:
        return

    def apply():
        if form.IsDisposed:
            return
        try:
            core = form.webview.CoreWebView2
            if core is None:
                return
            minimized = not form.Visible or form.WindowState == FormWindowState.Minimized
            core.ExecuteScriptAsync(
                "window.dispatchEvent(new CustomEvent('workbench-minimized',{detail:"
                + json.dumps(minimized) + "}))"
            )
            # Memory reduction is advisory on older WebView2 runtimes. Do not freeze active requests.
            from Microsoft.Web.WebView2.Core import CoreWebView2MemoryUsageTargetLevel as Level
            core.MemoryUsageTargetLevel = Level.Low if minimized else Level.Normal
        except Exception:
            logging.debug("WebView2 memory policy unavailable", exc_info=True)

    form.BeginInvoke(Action(apply))



def setup_tray(window, version):
    from System.Windows.Forms import (CloseReason, ContextMenuStrip, FormWindowState,
                                      MouseButtons, NotifyIcon, ToolStripMenuItem)
    form = window.native
    tray = NotifyIcon()
    menu = ContextMenuStrip()
    exiting = False

    def restore(*_):
        form.Show()
        if form.WindowState == FormWindowState.Minimized:
            form.WindowState = FormWindowState.Normal
        form.Activate()

    def quit_app(*_):
        nonlocal exiting
        exiting = True
        form.Close()

    def closing(sender, args):
        if not exiting and args.CloseReason == CloseReason.UserClosing:
            args.Cancel = True
            form.Hide()

    def dispose(*_):
        tray.Visible = False
        tray.Dispose()
        menu.Dispose()

    def click(sender, args):
        if args.Button == MouseButtons.Left:
            restore()

    try:
        for label, callback in (("打开 Workbench", restore), ("退出 Workbench", quit_app)):
            item = ToolStripMenuItem(label)
            item.Click += callback
            menu.Items.Add(item)
        tray.Icon = form.Icon
        tray.Text = f"Workbench {version}"
        tray.ContextMenuStrip = menu
        tray.MouseClick += click
        tray.Visible = True
        form.VisibleChanged += lambda *_: sync_window_mode(window) if not exiting else None
        form.FormClosing += closing
        form.FormClosed += dispose
        window.confirm_close = False
        window._tray = tray
    except Exception:
        dispose()
        raise
    return tray


def show_desktop(home: Path, version: str, confirm_start, dismiss=None) -> None:
    import webview
    from webview.menu import Menu, MenuAction

    webview.settings["ALLOW_DOWNLOADS"] = True
    window = webview.create_window(f"Workbench {version}", URL, width=1280, height=830,
                                    min_size=(740, 540), confirm_close=True,
                                    hidden=START_IN_TRAY, focus=not START_IN_TRAY)
    update_lock = Lock()

    def loaded():
        # 服务监听成功并不表示模板和 JS 能正常打开。实际显示群发页后再记住新版。
        if (window.get_current_url() or "").rstrip("/") == URL and window.evaluate_js(
            "!!document.getElementById('send-console') && document.documentElement.dataset.workbenchReady === '1'"
        ):
            confirm_start()

    if dismiss is not None:
        window.events.shown += dismiss
    window.events.loaded += loaded
    if sys.platform == "win32":
        if START_IN_TRAY:
            # pywebview briefly shows an invisible form to initialize WebView2.
            # Keep it out of the taskbar and prevent activation during that step.
            import ctypes
            from ctypes import wintypes
            user = ctypes.windll.user32

            def suppress_taskbar():
                hwnd = wintypes.HWND(window.native.Handle.ToInt64())
                style = user.GetWindowLongW(hwnd, -20)
                user.SetWindowLongW(hwnd, -20, (style | 0x08000080) & ~0x40000)

            window.events.before_show += suppress_taskbar

        def install_tray():
            from System import Action
            def install():
                try:
                    setup_tray(window, version)
                    if START_IN_TRAY:
                        # Called via Invoke after the hidden form has been initialized.
                        window.focus = True
                        hwnd = wintypes.HWND(window.native.Handle.ToInt64())
                        style = user.GetWindowLongW(hwnd, -20)
                        user.SetWindowLongW(hwnd, -20, (style & ~0x08000080) | 0x40000)
                        sync_window_mode(window)
                except Exception:
                    logging.exception("Tray unavailable")
                    if START_IN_TRAY:
                        window.native.Close()
            window.native.Invoke(Action(install))

        window.events.shown += install_tray

        def sync_mode():
            sync_window_mode(window)

        window.events.minimized += sync_mode
        window.events.restored += sync_mode
        window.events.maximized += sync_mode
        window.events.loaded += sync_mode

    def notify(text):
        if not window.events.closed.is_set():
            window.run_js("alert(" + json.dumps(text) + ")")

    def update():
        if not update_lock.acquire(blocking=False):
            return
        try:
            if (home / "pending").exists():
                notify("更新已准备好，下次打开 Workbench 时生效。")
                return
            import desktop_updates
            release = desktop_updates.check(version)
            # 检查网络期间可能已退出。窗口关闭后不能再请求原生弹窗。
            if window.events.closed.is_set():
                return
            note = ""
            if (BUNDLED / "codex_tools.py").exists():
                from codex_tools import codex_home, differences, skills
                home_dir = codex_home()
                if any((home_dir / "skills" / p.name).exists() for p in skills()):
                    if next(differences(home_dir), None):
                        note = "\nCodex 技能与安装包不同，可重新运行安装程序更新。"
            if not release:
                notify(f"当前版本 {version}，没有可用的兼容更新。" + note)
                return
            if window.create_confirmation_dialog("检查更新", f"发现 Workbench {release.version}。下载更新并在下次打开时启用？" + note):
                desktop_updates.stage(release, home / "versions", BUNDLED)
                write_marker(home / "pending", release.version)
                notify("下载和校验已完成。当前任务将继续，下次打开时备份数据并升级。")
        except Exception:
            logging.exception("Desktop update failed")
            notify("未能完成更新，当前版本仍可使用。请检查网络或查看数据目录中的 desktop.log。")
        finally:
            update_lock.release()

    def open_folder():
        if sys.platform == "win32":
            os.startfile(str(home))
        else:
            subprocess.Popen(["open", str(home)])

    def background():
        if getattr(window, "_tray", None) is not None:
            window.hide()
        else:
            window.minimize()

    menu = Menu("工作台", [MenuAction("收起到系统托盘" if sys.platform == "win32" else "最小化", background),
                         MenuAction("检查更新…", update), MenuAction("打开数据目录", open_folder)])
    icon = BUNDLED / "app/static/workbench.ico"
    webview.start(icon=str(icon) if sys.platform == "win32" and icon.is_file() else None,
                  gui="edgechromium" if sys.platform == "win32" else None, menu=[menu], localization={
        "global.quitConfirmation": "退出后定时发送会停止，正在处理的任务将先结束。确定退出？",
        "global.ok": "确定", "global.cancel": "取消", "global.quit": "退出",
    })


class AlreadyOpen(OSError):
    pass


class DuplicateInstance(AlreadyOpen):
    """本数据目录已有实例持锁，包括窗口尚未显示的阶段。"""


def activate_existing(home: Path) -> None:
    import ctypes
    from ctypes import wintypes

    # 第一个字节由 Windows 锁定。只读取后面的 PID，避免激活其他工作台。
    try:
        with (home / "desktop.lock").open("rb", buffering=0) as lock:
            lock.seek(1)
            owner = int(lock.read(24))
    except (ValueError, OSError):
        return  # 首个进程刚拿到锁或正在退出。
    user = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(handle, _):
        hwnd = wintypes.HWND(handle)
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == owner:
            title = ctypes.create_unicode_buffer(64)
            user.GetWindowTextW(hwnd, title, len(title))
            if title.value.startswith("Workbench ") and not user.GetWindow(hwnd, 4):
                if not user.IsWindowVisible(hwnd):
                    user.ShowWindowAsync(hwnd, 5)
                if user.IsIconic(hwnd):
                    user.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
                user.SetForegroundWindow(hwnd)
                return False
        return True

    user.EnumWindows(visit, 0)


@contextmanager
def single_instance(home: Path):
    # 锁由系统随进程释放。端口变化、残留文件都不会让第二个调度器启动。
    home.mkdir(parents=True, exist_ok=True)
    with (home / "desktop.lock").open("a+b", buffering=0) as lock:
        if sys.platform == "win32":
            import ctypes
            import msvcrt
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(lock.fileno()))
            # 与旧版 msvcrt.locking 锁住同一字节。直接区分锁冲突和磁盘错误。
            if not kernel.LockFile(handle, 0, 0, 1, 0):
                code = ctypes.get_last_error()
                if code == 33:  # ERROR_LOCK_VIOLATION
                    raise DuplicateInstance("工作台已启动。")
                raise ctypes.WinError(code)
            lock.truncate(1)
            lock.seek(1)
            lock.write(str(os.getpid()).encode("ascii"))
        else:
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DuplicateInstance("工作台已启动。") from exc
        yield


def legacy_workbench(port: int) -> bool:
    # 旧版没有文件锁。仅查询回环地址的接口描述，不带凭据，不跟随重定向。
    from http.client import HTTPConnection, HTTPException
    try:
        with closing(HTTPConnection(HOST, port, timeout=1.5)) as conn:
            conn.request("GET", "/openapi.json")
            response = conn.getresponse()
            if response.status != 200:
                return False
            spec = json.loads(response.read(1024 * 1024))
            return isinstance(spec, dict) and isinstance(spec.get("info"), dict) and spec["info"].get("title") == "BD Email Workbench"
    except (OSError, HTTPException, ValueError, RecursionError):
        return False


def bind_local(listener: socket.socket, preferred: int) -> int:
    try:
        listener.bind((HOST, preferred))
    except OSError as exc:
        if exc.errno not in (errno.EADDRINUSE, errno.EACCES) and getattr(exc, "winerror", None) not in (10013, 10048):
            raise
        if legacy_workbench(preferred):
            raise AlreadyOpen("检测到旧版工作台正在运行。请先核对发送队列并正常退出旧版，再打开新版。") from exc
        # 由系统分配空闲端口，全程持有同一个套接字，避免先探测再绑定的竞争。
        listener.bind((HOST, 0))
    listener.listen()
    return listener.getsockname()[1]


def preload_windows() -> None:
    # 主线程加载 .NET，同时导入已校验的后端。两者成功后才进入服务生命周期并启动调度器。
    from concurrent.futures import ThreadPoolExecutor
    from importlib import import_module

    with ThreadPoolExecutor(max_workers=1) as pool:
        backend = pool.submit(import_module, "app.main")
        from webview.platforms.winforms import is_chromium
        if not is_chromium:
            raise RuntimeError("请安装 Microsoft Edge WebView2 Runtime 和 .NET Framework 4.8。")
        backend.result()


@contextmanager
def startup_feedback():
    if (BUNDLED / MANIFEST).is_file():
        verify_program(BUNDLED)
    done = Event()
    if sys.platform == "win32" and not START_IN_TRAY:
        Thread(target=_startup_notice, args=(done,), daemon=True).start()
    try:
        yield done.set
    finally:
        done.set()


def launch(home: Path) -> None:
    global PORT, URL
    with single_instance(home), socket.socket() as listener, startup_feedback() as dismiss:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        PORT = bind_local(listener, PORT)
        URL = f"http://{HOST}:{PORT}"
        prepare(home)
        core, upgrading = select_core(home)
        sys.path.insert(0, str(core))
        version = (core / "VERSION").read_text().strip()
        def confirm_start():
            nonlocal upgrading
            if upgrading:
                write_marker(home / "active", version)
                upgrading = False

        try:
            if upgrading:
                backup_before_update(home, version)
            if sys.platform == "win32":
                preload_windows()
            with local_server(listener):
                endpoint = home / "desktop.url.txt"
                endpoint.write_text(URL, encoding="ascii")
                try:
                    if sys.platform == "win32":
                        show_desktop(home, version, confirm_start, dismiss)
                    else:
                        show_desktop(home, version, confirm_start)
                finally:
                    endpoint.unlink(missing_ok=True)
        finally:
            if upgrading:
                # 保留失败版本供排查，允许再次下载同版本并重新校验。
                failed = home / "versions" / f"failed-{version}-{time.time_ns()}"
                core.rename(failed)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(BUNDLED))
    folder = user_folder()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        sys.stdout = sys.stderr = open(os.devnull, "w")
    logging.basicConfig(filename=folder / "desktop.log", encoding="utf-8", level=logging.WARNING)
    try:
        launch(folder)
    except DuplicateInstance:
        if sys.platform == "win32" and not START_IN_TRAY:
            activate_existing(folder)
    except AlreadyOpen as exc:
        if START_IN_TRAY:
            logging.error("%s", exc)
            sys.exit(12)
        if sys.platform != "win32":
            raise
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(exc), "Workbench 6.1.0", 0x30)
        sys.exit(12)
    except ProgramChanged as exc:
        logging.error("%s", exc)
        if START_IN_TRAY:
            sys.exit(12)
        if sys.platform != "win32":
            raise
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, f"{exc}\n\n已停止启动。请恢复原文件或重新安装程序，保留业务数据目录。",
                                        "Workbench 6.1.0 · 文件检查", 0x10)
        sys.exit(12)
    except Exception:
        logging.exception("Desktop launch failed")
        raise
