import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMainWindow, QPushButton, QWidget

from core.log_store import LogStore
from ui import MainWindow, SplunkConsoleOverlay


class ObservabilityMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_main_screen_exposes_splunk_and_monitoring_actions(self):
        host = QMainWindow()
        callbacks = (
            "_open_splunk_console",
            "_show_recent_logs",
            "_search_logs_from_menu",
            "_summarize_logs_from_menu",
            "_analyze_system_metrics_from_menu",
            "_open_plugin_settings",
        )
        for callback in callbacks:
            setattr(host, callback, Mock())

        panel = MainWindow._build_left_panel(host)
        buttons = {
            button.objectName(): button.text()
            for button in panel.findChildren(QPushButton)
        }

        expected = {
            "observabilitySplunkConsoleButton": "SPLUNK CONSOLE",
            "observabilityRecentLogsButton": "RECENT LOGS",
            "observabilitySearchLogsButton": "SEARCH LOGS",
            "observabilitySummaryButton": "LOG SUMMARY",
            "observabilitySystemAnalysisButton": "CPU / MEMORY TRENDS",
            "observabilitySplunkSettingsButton": "SPLUNK SETTINGS",
        }
        for object_name, label in expected.items():
            with self.subTest(menu_item=object_name):
                self.assertIn(label, buttons.get(object_name, ""))

        for object_name, callback in (
            ("observabilitySplunkConsoleButton", "_open_splunk_console"),
            ("observabilityRecentLogsButton", "_show_recent_logs"),
            ("observabilitySearchLogsButton", "_search_logs_from_menu"),
            ("observabilitySummaryButton", "_summarize_logs_from_menu"),
            ("observabilitySystemAnalysisButton", "_analyze_system_metrics_from_menu"),
            ("observabilitySplunkSettingsButton", "_open_plugin_settings"),
        ):
            panel.findChild(QPushButton, object_name).click()
            getattr(host, callback).assert_called_once()

        host.close()
        panel.deleteLater()

    def test_console_search_button_runs_the_selected_safe_filters(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        store = LogStore(Path(temp_dir.name) / "events.sqlite3")
        host = QWidget()
        callback = Mock()
        with (
            patch("core.log_capture.get_default_log_store", return_value=store),
            patch(
                "memory.config_manager.get_splunk_config",
                return_value={
                    "base_url": "",
                    "hec_url": "",
                    "forwarding_enabled": False,
                },
            ),
        ):
            overlay = SplunkConsoleOverlay(
                parent=host,
                on_action=callback,
                on_settings=Mock(),
            )
            overlay._query.setText("disk full")
            overlay._time_range.setCurrentIndex(2)
            overlay._category.setCurrentIndex(2)
            overlay._severity.setCurrentIndex(2)
            next(
                button for button in overlay.findChildren(QPushButton)
                if button.text() == "RUN SEARCH"
            ).click()

        action, parameters, title = callback.call_args.args
        self.assertEqual(action, "search_logs")
        self.assertEqual(parameters["category"], "tool")
        self.assertEqual(parameters["severity"], "error")
        self.assertEqual(parameters["text"], "disk full")
        self.assertEqual(parameters["limit"], 50)
        self.assertEqual(title, "LOG SEARCH")
        overlay.deleteLater()
        host.close()

    def test_console_lists_and_runs_saved_searches(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        store = LogStore(Path(temp_dir.name) / "events.sqlite3")
        store.save_saved_search("Disk errors", {"severity": "error"})
        host = QWidget()
        callback = Mock()
        with (
            patch("core.log_capture.get_default_log_store", return_value=store),
            patch(
                "memory.config_manager.get_splunk_config",
                return_value={
                    "base_url": "",
                    "hec_url": "",
                    "forwarding_enabled": False,
                },
            ),
        ):
            overlay = SplunkConsoleOverlay(
                parent=host,
                on_action=callback,
                on_settings=Mock(),
            )
            overlay._saved_searches.setCurrentRow(0)
            next(
                button for button in overlay.findChildren(QPushButton)
                if button.text() == "RUN SELECTED"
            ).click()

        action, parameters, title = callback.call_args.args
        self.assertEqual(action, "search_logs")
        self.assertEqual(parameters["severity"], "error")
        self.assertEqual(parameters["limit"], 50)
        self.assertEqual(title, "SAVED SEARCH: Disk errors")
        overlay.deleteLater()
        host.close()

    def test_console_saves_the_current_filter_for_later_voice_or_screen_use(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        store = LogStore(Path(temp_dir.name) / "events.sqlite3")
        host = QWidget()
        with (
            patch("core.log_capture.get_default_log_store", return_value=store),
            patch(
                "memory.config_manager.get_splunk_config",
                return_value={
                    "base_url": "",
                    "hec_url": "",
                    "forwarding_enabled": False,
                },
            ),
            patch("ui.QInputDialog.getText", return_value=("Disk errors", True)),
        ):
            overlay = SplunkConsoleOverlay(
                parent=host,
                on_action=Mock(),
                on_settings=Mock(),
            )
            overlay._query.setText("disk full")
            overlay._severity.setCurrentIndex(2)
            next(
                button for button in overlay.findChildren(QPushButton)
                if button.text() == "SAVE SEARCH"
            ).click()

        saved = store.get_saved_search("Disk errors")
        self.assertEqual(saved["parameters"]["text"], "disk full")
        self.assertEqual(saved["parameters"]["severity"], "error")
        self.assertEqual(overlay._tabs.currentIndex(), 2)
        overlay.deleteLater()
        host.close()


if __name__ == "__main__":
    unittest.main()
