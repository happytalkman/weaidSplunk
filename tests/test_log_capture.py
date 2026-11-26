import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


class LogCaptureTests(unittest.TestCase):
    def setUp(self):
        try:
            import core.log_capture as log_capture
            from core.log_store import LogStore
        except ModuleNotFoundError as exc:
            self.fail(f"core.log_capture is not implemented: {exc}")

        self.log_capture = log_capture
        self.LogStore = LogStore
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = LogStore(Path(self.temp_dir.name) / "events.sqlite3")

    def search(self):
        return self.store.search_events(
            start_time=None,
            end_time=None,
            category=None,
            severity=None,
            text=None,
            limit=20,
        )

    def test_default_store_uses_memory_directory(self):
        import memory.memory_manager as memory_manager

        memory_path = Path(self.temp_dir.name) / "memory.json"
        self.log_capture.get_default_log_store.cache_clear()
        with patch.object(memory_manager, "MEMORY_PATH", memory_path):
            default_store = self.log_capture.get_default_log_store()
        self.addCleanup(self.log_capture.get_default_log_store.cache_clear)

        self.assertEqual(default_store.path, memory_path.with_name("logs.sqlite3"))

    def test_event_capture_omits_transcript_and_raw_tool_arguments(self):
        capture_summary = self.log_capture.capture_session_summary
        capture_tool = self.log_capture.capture_tool_event

        capture_summary(self.store, "Discussed system monitoring.", session_id="session-1")
        capture_tool(self.store, name="search_logs", outcome="success", duration_ms=42)

        events = self.search()
        summary = next(event for event in events if event.category == "conversation")
        tool = next(event for event in events if event.category == "tool")
        self.assertEqual(summary.message, "Discussed system monitoring.")
        self.assertEqual(summary.metadata, {"session_id": "session-1"})
        self.assertEqual(
            tool.metadata,
            {"tool_name": "search_logs", "outcome": "success", "duration_ms": 42},
        )
        self.assertNotIn("raw_arguments", repr(tool.metadata))

    def test_system_status_snapshot_is_stored(self):
        self.log_capture.capture_system_status(
            self.store, {"cpu_percent": 23.5, "memory_percent": 48.0}
        )

        events = self.search()

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].category, "system")
        self.assertEqual(events[0].metadata, {"cpu_percent": 23.5, "memory_percent": 48.0})

    def test_background_monitor_result_is_logged(self):
        import actions.background_monitor as background_monitor
        import memory.memory_manager as memory_manager

        memory_path = Path(self.temp_dir.name) / "memory.json"
        self.log_capture.get_default_log_store.cache_clear()
        with (
            patch.object(memory_manager, "MEMORY_PATH", memory_path),
            patch.object(background_monitor, "_load", return_value={}),
            patch.object(background_monitor, "_save"),
            patch("builtins.print"),
        ):
            result = background_monitor.add_monitor("observability")
            default_store = self.log_capture.get_default_log_store()
        self.addCleanup(self.log_capture.get_default_log_store.cache_clear)

        self.assertEqual(result, "Now monitoring: observability")
        events = default_store.search_events(
            start_time=None,
            end_time=datetime.now(timezone.utc),
            category="monitor",
            severity=None,
            text=None,
            limit=10,
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].metadata["topic"], "observability")
        self.assertEqual(events[0].metadata["action"], "add")
