import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


class LogAnalyticsTests(unittest.TestCase):
    def setUp(self):
        try:
            from actions.search_logs import search_logs
            from actions.summarize_logs import summarize_logs
            from core.log_store import LogEvent, LogStore
        except ModuleNotFoundError as exc:
            self.fail(f"log analytics is not implemented: {exc}")

        self.search_logs = search_logs
        self.summarize_logs = summarize_logs
        self.LogEvent = LogEvent
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = LogStore(Path(self.temp_dir.name) / "events.sqlite3")

    def search(self, parameters):
        with patch("actions.search_logs.get_default_log_store", return_value=self.store):
            return self.search_logs(parameters)

    def summarize(self, parameters):
        with patch("actions.summarize_logs.get_default_log_store", return_value=self.store):
            return self.summarize_logs(parameters)

    def add_event(self, *, category="tool", severity="info", message="ok", timestamp=None):
        return self.store.add_event(
            self.LogEvent(
                timestamp=timestamp or datetime.now(timezone.utc),
                category=category,
                event_name="test_event",
                source="jarvis",
                severity=severity,
                message=message,
                metadata={},
            )
        )

    def test_search_logs_uses_validated_filters(self):
        now = datetime.now(timezone.utc)
        self.add_event(category="tool", message="matching event", timestamp=now)
        self.add_event(category="monitor", message="other category", timestamp=now)

        result = json.loads(
            self.search(
                {
                    "start_time": (now - timedelta(minutes=1)).isoformat(),
                    "end_time": (now + timedelta(minutes=1)).isoformat(),
                    "category": "tool",
                    "severity": "info",
                    "text": "matching",
                    "limit": 10,
                }
            )
        )

        self.assertEqual(result["scope"]["category"], "tool")
        self.assertEqual(result["scope"]["severity"], "info")
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["message"], "matching event")

    def test_search_scope_reports_local_and_configured_splunk_sources(self):
        remote_client = unittest.mock.Mock()
        remote_client.search_events.return_value = []
        with (
            patch("actions.search_logs.get_default_log_store", return_value=self.store),
            patch("actions.search_logs.get_splunk_config", return_value=object()),
            patch("actions.search_logs.SplunkClient", return_value=remote_client),
        ):
            result = json.loads(self.search_logs({}))

        self.assertEqual(result["scope"]["sources"], ["local", "splunk"])

    def test_summary_scope_reports_local_and_configured_splunk_sources(self):
        remote_client = unittest.mock.Mock()
        remote_client.aggregate_events.return_value = {
            "total_events": 0,
            "by_category": {},
            "by_severity": {},
            "by_event_name": {},
            "first_timestamp": None,
            "last_timestamp": None,
        }
        with (
            patch("actions.summarize_logs.get_default_log_store", return_value=self.store),
            patch("actions.summarize_logs.get_splunk_config", return_value=object()),
            patch("actions.summarize_logs.SplunkClient", return_value=remote_client),
        ):
            result = json.loads(self.summarize_logs({}))

        self.assertEqual(result["scope"]["sources"], ["local", "splunk"])

    def test_search_logs_rejects_invalid_time_range_and_limit(self):
        invalid_range = json.loads(
            self.search(
                {
                    "start_time": "2026-03-02T00:00:00Z",
                    "end_time": "2026-03-01T00:00:00Z",
                }
            )
        )
        invalid_limit = json.loads(self.search({"limit": 201}))
        invalid_timestamp = json.loads(self.search({"start_time": "yesterday"}))
        invalid_category = json.loads(self.search({"category": "unknown"}))
        invalid_severity = json.loads(self.search({"severity": "warning"}))

        self.assertIn("error", invalid_range)
        self.assertIn("error", invalid_limit)
        self.assertIn("error", invalid_timestamp)
        self.assertIn("error", invalid_category)
        self.assertIn("error", invalid_severity)

    def test_empty_search_returns_no_matches(self):
        result = json.loads(self.search({"text": "missing"}))

        self.assertEqual(result["results"], [])
        self.assertEqual(result["message"], "No matching log events found.")

    def test_summary_aggregates_all_matching_events(self):
        now = datetime.now(timezone.utc)
        for index in range(205):
            self.add_event(message=f"event {index}", timestamp=now + timedelta(seconds=index))

        result = json.loads(self.summarize({"category": "tool"}))

        self.assertEqual(result["summary"]["total_events"], 205)
        self.assertEqual(result["summary"]["by_category"], {"tool": 205})


if __name__ == "__main__":
    unittest.main()
