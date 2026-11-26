import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


class LogUiTests(unittest.TestCase):
    def setUp(self):
        try:
            from core.log_store import LogEvent, LogStore
            from core.log_ui import (
                build_recent_log_report,
                format_log_action_result,
                format_recent_log_report,
                request_clear_local_logs,
            )
        except ModuleNotFoundError as exc:
            self.fail(f"log inspection UI support is not implemented: {exc}")

        self.LogEvent = LogEvent
        self.build_recent_log_report = build_recent_log_report
        self.format_log_action_result = format_log_action_result
        self.format_recent_log_report = format_recent_log_report
        self.request_clear_local_logs = request_clear_local_logs
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = LogStore(Path(self.temp_dir.name) / "events.sqlite3")

    def add_event(self, message, timestamp, *, queue_for_forwarding=False):
        return self.store.add_event(
            self.LogEvent(
                timestamp=timestamp,
                category="tool",
                event_name="tool_execution",
                source="jarvis",
                severity="info",
                message=message,
                metadata={},
            ),
            queue_for_forwarding=queue_for_forwarding,
        )

    def all_events(self):
        return self.store.search_events(
            start_time=None,
            end_time=None,
            category=None,
            severity=None,
            text=None,
            limit=200,
        )

    def test_recent_logs_show_scope_and_source(self):
        now = datetime.now(timezone.utc)
        self.add_event("recent activity", now - timedelta(minutes=5))

        report = self.build_recent_log_report(self.store, now=now)

        self.assertEqual(report["scope"]["source"], "local")
        self.assertEqual(report["scope"]["limit"], 20)
        self.assertEqual(report["results"][0]["source"], "local")
        self.assertEqual(report["results"][0]["message"], "recent activity")
        self.assertEqual(report["retention_days"], 30)

    def test_recent_log_content_fits_the_content_panel_limit(self):
        now = datetime.now(timezone.utc)
        for index in range(20):
            self.add_event(f"event {index}: {'x' * 240}", now - timedelta(seconds=index))

        report = self.build_recent_log_report(self.store, now=now)
        content = self.format_recent_log_report(report)

        self.assertLessEqual(len(content), 4000)
        self.assertIn("Showing 8 of 20", content)

    def test_log_action_content_keeps_scope_source_and_partial_warning(self):
        import json

        payload = {
            "scope": {"category": "tool", "limit": 20, "sources": ["local", "splunk"]},
            "results": [
                {
                    "source": "splunk",
                    "timestamp": "2026-03-01T12:00:00+00:00",
                    "category": "tool",
                    "severity": "info",
                    "message": "search completed",
                }
            ],
            "message": "Found 1 matching log event(s).",
            "warning": "Splunk was unavailable for one source.",
        }

        content = self.format_log_action_result(json.dumps(payload))

        self.assertIn("category=tool", content)
        self.assertIn("Sources: local, splunk", content)
        self.assertIn("[splunk]", content)
        self.assertIn("search completed", content)
        self.assertIn("partial", content.lower())

    def test_clear_logs_requires_confirmation_and_only_clears_local_data(self):
        now = datetime.now(timezone.utc)
        self.add_event("keep until confirmed", now, queue_for_forwarding=True)
        self.store.add_system_metric_sample(
            timestamp=now,
            metrics={"cpu_percent": 41.0},
        )
        gate = {}
        refreshes = []

        def capture_confirmation(**kwargs):
            gate.update(kwargs)
            return "confirmation pending"

        with patch("core.log_ui.confirm_gate.request", side_effect=capture_confirmation):
            result = self.request_clear_local_logs(self.store, on_cleared=refreshes.append)

        self.assertEqual(result, "confirmation pending")
        self.assertEqual(len(self.all_events()), 1)
        self.assertEqual(
            len(self.store.search_system_metric_samples(
                start_time=now - timedelta(minutes=1),
                end_time=now + timedelta(minutes=1),
                limit=10,
            )),
            1,
        )
        self.assertIn("remote Splunk data", gate["detail"])
        self.assertEqual(refreshes, [])

        completed = gate["run"]()

        self.assertIn("Splunk data is unchanged", completed)
        self.assertEqual(self.all_events(), [])
        self.assertEqual(
            self.store.search_system_metric_samples(
                start_time=None,
                end_time=None,
                limit=10,
            ),
            [],
        )
        self.assertEqual(
            self.store.get_forwarding_status(),
            {"pending": 0, "failed": 0, "forwarded": 0},
        )
        self.assertEqual(refreshes, [2])

    def test_retention_prunes_only_events_older_than_30_days(self):
        now = datetime.now(timezone.utc)
        self.add_event("expired", now - timedelta(days=31))
        self.add_event("at cutoff", now - timedelta(days=30))
        self.add_event("recent", now - timedelta(days=1))

        report = self.build_recent_log_report(self.store, now=now)

        self.assertEqual(
            {event.message for event in self.all_events()},
            {"at cutoff", "recent"},
        )
        self.assertEqual(
            {event["message"] for event in report["results"]},
            {"at cutoff", "recent"},
        )


if __name__ == "__main__":
    unittest.main()
