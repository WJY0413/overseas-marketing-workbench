"""Desktop lifecycle checks without native windows, external calls, or user data."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import desktop
from app.services import power_awake


class DesktopLaunchTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        from desktop_updates import version_key
        major, minor, patch = version_key((desktop.BUNDLED / "VERSION").read_text().strip())
        self.next_version = f"{major}.{minor}.{patch+1}"
        self.candidate = self.home / "versions" / self.next_version
        (self.candidate / "app").mkdir(parents=True)
        (self.candidate / "app/__init__.py").touch()
        (self.candidate / "VERSION").write_text(self.next_version)

    def test_entry_is_promoted_only_after_success(self):
        desktop.write_marker(self.home / "pending", self.next_version)
        self.assertEqual(desktop.select_core(self.home), (self.candidate, True))
        self.assertEqual(desktop.select_core(self.home), (desktop.BUNDLED, False))
        desktop.write_marker(self.home / "active", self.next_version)
        self.assertEqual(desktop.select_core(self.home), (self.candidate, False))

    def test_older_minor_cannot_replace_bundled_core(self):
        desktop.write_marker(self.home / "pending", "6.1.1")
        self.assertEqual(desktop.select_core(self.home), (desktop.BUNDLED, False))

    def test_invalid_marker_does_not_override_valid_core(self):
        desktop.write_marker(self.home / "active", self.next_version)
        desktop.write_marker(self.home / "pending", "../../bad")
        with self.assertLogs(level="WARNING"):
            self.assertEqual(desktop.select_core(self.home), (self.candidate, False))

    def test_menu_stages_only_after_confirmation(self):
        window = Mock()
        window.events.closed.is_set.return_value = False
        window.get_current_url.return_value = desktop.URL + "/"
        actions = {}
        def action(title, callback):
            actions[title] = callback
        menus = SimpleNamespace(Menu=lambda title, items: items, MenuAction=action)
        view = SimpleNamespace(settings={}, create_window=Mock(return_value=window), start=Mock())
        confirmed = Mock()
        with patch.dict("sys.modules", {"webview": view, "webview.menu": menus}), \
                patch("desktop_updates.check", return_value=SimpleNamespace(version=self.next_version)), \
                patch("desktop_updates.stage") as stage:
            # 模拟 pywebview 的事件订阅与窗口加载。
            class Hook(list):
                def __iadd__(self, fn):
                    self.append(fn)
                    return self
            for event in ("loaded", "shown", "minimized", "restored", "maximized"):
                setattr(window.events, event, Hook())
            desktop.show_desktop(self.home, "6.0", confirmed)
            window.evaluate_js.return_value = False
            window.events.loaded[0]()
            confirmed.assert_not_called()
            window.evaluate_js.return_value = True
            window.events.loaded[0]()
            confirmed.assert_called_once()
            window.events.closed.is_set.return_value = True
            actions["检查更新…"]()
            window.create_confirmation_dialog.assert_not_called()
            window.events.closed.is_set.return_value = False
            window.create_confirmation_dialog.return_value = False
            actions["检查更新…"]()
            stage.assert_not_called()
            window.create_confirmation_dialog.return_value = True
            actions["检查更新…"]()
            stage.assert_called_once()
            self.assertEqual((self.home / "pending").read_text(), self.next_version)
            self.assertFalse((self.home / "active").exists())

    def test_mac_idle_guard_is_shared_and_released(self):
        with patch.object(power_awake.platform, "system", return_value="Darwin"), \
                patch.object(power_awake.subprocess, "Popen") as launch, \
                patch.object(power_awake, "_caffeinate", None), patch.object(power_awake, "_last_active", False):
            launch.return_value.poll.return_value = None
            self.assertTrue(power_awake.keep_system_awake()["active"])
            self.assertTrue(power_awake.keep_system_awake()["active"])
            launch.assert_called_once()
            self.assertFalse(power_awake.release_system_awake()["active"])
            launch.return_value.terminate.assert_called_once()

    def test_notice_dismissed_on_failure(self):
        with self.assertRaisesRegex(RuntimeError, "startup"):
            with desktop.startup_feedback() as dismiss:
                raise RuntimeError("startup")
        self.assertTrue(dismiss.__self__.is_set())

    def test_native_library_created_only_for_native_pages(self):
        from app import main
        native = self.home / "linkedin_people_master.sqlite"
        custom = self.home / "external.sqlite"
        settings = SimpleNamespace(data_dir=self.home, linkedin_master_sqlite_path=str(custom),
                                   linkedin_master_path=custom)
        with patch.object(main, "get_settings", return_value=settings):
            main._linkedin_page_settings()
            self.assertFalse(native.exists())
            self.assertFalse(custom.exists())
            settings.linkedin_master_sqlite_path = None
            settings.linkedin_master_path = native
            main._linkedin_page_settings()
            self.assertGreater(native.stat().st_size, 0)
            original = native.read_bytes()
            main._linkedin_page_settings()
            self.assertEqual(native.read_bytes(), original)

    def test_minimize_restore_reads_latest_state_without_restarting_server(self):
        core = Mock()
        pending = []
        form = SimpleNamespace(IsDisposed=False, Visible=True, WindowState="minimized", BeginInvoke=pending.append,
                               webview=SimpleNamespace(CoreWebView2=core))
        window = SimpleNamespace(native=form)
        modules = {
            "System": SimpleNamespace(Action=lambda callback: callback),
            "System.Windows.Forms": SimpleNamespace(FormWindowState=SimpleNamespace(Minimized="minimized")),
            "Microsoft.Web.WebView2.Core": SimpleNamespace(
                CoreWebView2MemoryUsageTargetLevel=SimpleNamespace(Low="low", Normal="normal")),
        }
        with patch.dict("sys.modules", modules), patch.object(desktop, "local_server") as server:
            desktop.sync_window_mode(window)
            pending.pop()()
            self.assertEqual(core.MemoryUsageTargetLevel, "low")
            self.assertIn("detail:true", core.ExecuteScriptAsync.call_args.args[0])
            desktop.sync_window_mode(window)
            form.WindowState = "maximized"
            pending.pop()()
            self.assertEqual(core.MemoryUsageTargetLevel, "normal")
            self.assertIn("detail:false", core.ExecuteScriptAsync.call_args.args[0])
            form.Visible = False
            desktop.sync_window_mode(window)
            pending.pop()()
            self.assertEqual(core.MemoryUsageTargetLevel, "low")
            server.assert_not_called()
