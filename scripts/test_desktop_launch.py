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
        self.candidate = self.home / "versions" / "6.0.1"
        (self.candidate / "app").mkdir(parents=True)
        (self.candidate / "app/__init__.py").touch()
        (self.candidate / "VERSION").write_text("6.0.1")

    def test_entry_is_promoted_only_after_success(self):
        desktop.write_marker(self.home / "pending", "6.0.1")
        self.assertEqual(desktop.select_core(self.home), (self.candidate, True))
        self.assertEqual(desktop.select_core(self.home), (desktop.BUNDLED, False))
        desktop.write_marker(self.home / "active", "6.0.1")
        self.assertEqual(desktop.select_core(self.home), (self.candidate, False))

    def test_invalid_marker_does_not_override_valid_core(self):
        desktop.write_marker(self.home / "active", "6.0.1")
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
                patch("desktop_updates.check", return_value=SimpleNamespace(version="6.0.1")), \
                patch("desktop_updates.stage") as stage:
            # 模拟 pywebview 的事件订阅与窗口加载。
            class Hook(list):
                def __iadd__(self, fn):
                    self.append(fn)
                    return self
            window.events.loaded = Hook()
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
            self.assertEqual((self.home / "pending").read_text(), "6.0.1")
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
