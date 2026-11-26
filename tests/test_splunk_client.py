import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


class SplunkClientTests(unittest.TestCase):
    def setUp(self):
        try:
            from core.log_store import LogEvent, LogStore
            from core.splunk_client import SplunkClient, SplunkConfig, SplunkError
        except ModuleNotFoundError as exc:
            self.fail(f"Splunk integration is not implemented: {exc}")

        self.LogEvent = LogEvent
        self.LogStore = LogStore
        self.SplunkClient = SplunkClient
        self.SplunkConfig = SplunkConfig
        self.SplunkError = SplunkError
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = LogStore(Path(self.temp_dir.name) / "events.sqlite3")
        self.config = SplunkConfig(
            base_url="https://splunk.example.test:8089",
            hec_url="https://splunk.example.test:8088/services/collector/event",
            token_secret_ref="env:TEST_JARVIS_SPLUNK_CREDENTIALS",
            index="main",
            forwarding_enabled=False,
        )
        self.credentials = patch.dict(
            os.environ,
            {
                "TEST_JARVIS_SPLUNK_CREDENTIALS": json.dumps(
                    {"search_token": "rest-secret", "hec_token": "hec-secret"}
                )
            },
        )
        self.credentials.start()
        self.addCleanup(self.credentials.stop)

    def make_event(self, message="test event"):
        return self.LogEvent(
            timestamp=datetime.now(timezone.utc),
            category="tool",
            event_name="tool_execution",
            source="jarvis",
            severity="info",
            message=message,
            metadata={"tool_name": "search_logs", "outcome": "success"},
        )

    def test_config_rejects_invalid_endpoint(self):
        with self.assertRaises(ValueError):
            self.SplunkConfig(
                base_url="file:///tmp/splunk",
                hec_url="https://splunk.example.test:8088/services/collector/event",
                token_secret_ref="env:TEST_JARVIS_SPLUNK_CREDENTIALS",
                index="main",
                forwarding_enabled=False,
            )
        with self.assertRaises(ValueError):
            replace(self.config, base_url="https://splunk.example.test:99999")

    def test_secret_is_not_serialized_or_returned(self):
        public_config = json.dumps(self.config.to_public_dict())
        self.assertNotIn("secret", public_config)
        self.assertNotIn("token_secret_ref", public_config)
        self.assertNotIn("rest-secret", public_config)
        self.assertNotIn("hec-secret", public_config)

    def test_splunk_settings_default_off_and_store_only_secret_reference(self):
        from memory import config_manager

        config_path = Path(self.temp_dir.name) / "config" / "api_keys.json"
        with (
            patch.object(config_manager, "CONFIG_DIR", config_path.parent),
            patch.object(config_manager, "CONFIG_FILE", config_path),
        ):
            defaults = config_manager.get_splunk_config()
            config_manager.save_splunk_config(
                {
                    "base_url": self.config.base_url,
                    "hec_url": self.config.hec_url,
                    "token_secret_ref": self.config.token_secret_ref,
                }
            )
            saved = config_manager.get_splunk_config()

        self.assertFalse(defaults["forwarding_enabled"])
        self.assertFalse(saved["forwarding_enabled"])
        self.assertEqual(saved["token_secret_ref"], self.config.token_secret_ref)
        self.assertNotIn("rest-secret", config_path.read_text(encoding="utf-8"))
        self.assertNotIn("hec-secret", config_path.read_text(encoding="utf-8"))

    def test_hec_payload_uses_structured_event(self):
        response = type("Response", (), {"status_code": 200, "text": "ok"})()
        with patch("core.splunk_client.requests.post", return_value=response) as post:
            self.SplunkClient(self.config).forward_event(self.make_event())

        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["event"]["category"], "tool")
        self.assertEqual(payload["event"]["event_name"], "tool_execution")
        self.assertEqual(payload["event"]["metadata"]["tool_name"], "search_logs")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Splunk hec-secret")
        self.assertNotIn("hec-secret", json.dumps(payload))

    def test_rest_search_parses_source_labelled_events(self):
        row = {
            "result": {
                "_time": "2026-03-01T12:00:00+00:00",
                "category": "tool",
                "event_name": "tool_execution",
                "source": "jarvis",
                "severity": "info",
                "message": "search completed",
                "metadata": {"tool_name": "search_logs"},
            }
        }
        response = type(
            "Response",
            (),
            {
                "status_code": 200,
                "iter_lines": lambda self, decode_unicode=True: iter(
                    [json.dumps(row).encode("utf-8")]
                ),
            },
        )()
        with patch("core.splunk_client.requests.post", return_value=response):
            events = self.SplunkClient(self.config).search_events(
                start_time=datetime(2026, 3, 1, tzinfo=timezone.utc),
                end_time=datetime(2026, 3, 2, tzinfo=timezone.utc),
                category="tool",
                text="search",
                limit=10,
            )

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].source, "splunk")
        self.assertEqual(events[0].metadata["event_source"], "jarvis")
        self.assertEqual(events[0].message, "search completed")

    def test_forwarding_requires_explicit_opt_in(self):
        from core.log_capture import capture_session_summary
        from memory import config_manager

        with patch.object(config_manager, "get_splunk_config", return_value={
            "base_url": "",
            "hec_url": "",
            "token_secret_ref": "",
            "index": "main",
            "forwarding_enabled": False,
        }):
            capture_session_summary(self.store, "local only", session_id="s1")

        self.assertEqual(
            self.store.list_pending_forward_events(
                now=datetime.now(timezone.utc) + timedelta(seconds=1)
            ),
            [],
        )

        with patch.object(config_manager, "get_splunk_config", return_value={
            "base_url": self.config.base_url,
            "hec_url": self.config.hec_url,
            "token_secret_ref": self.config.token_secret_ref,
            "index": "main",
            "forwarding_enabled": True,
        }):
            capture_session_summary(self.store, "approved forwarding", session_id="s2")

        pending = self.store.list_pending_forward_events(
            now=datetime.now(timezone.utc) + timedelta(seconds=1)
        )
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0][0].message, "approved forwarding")

    def test_retry_stops_after_five_attempts(self):
        event_id = self.store.add_event(self.make_event(), queue_for_forwarding=True)
        now = datetime.now(timezone.utc)
        for _ in range(5):
            self.store.mark_forward_retry(
                event_id,
                retry_at=now - timedelta(seconds=1),
                error_code="splunk_unavailable",
            )

        self.assertEqual(self.store.list_pending_forward_events(now=now), [])
        self.assertEqual(
            self.store.get_forwarding_status(),
            {"pending": 0, "failed": 1, "forwarded": 0},
        )
        self.assertEqual(
            len(self.store.search_events(
                start_time=None,
                end_time=None,
                category=None,
                severity=None,
                text=None,
                limit=10,
            )),
            1,
        )

    def test_successful_forward_keeps_original_local_event(self):
        from core.splunk_client import process_forward_queue

        config = replace(self.config, forwarding_enabled=True)
        event_id = self.store.add_event(self.make_event(), queue_for_forwarding=True)
        with patch.object(self.SplunkClient, "forward_event", return_value=None):
            report = process_forward_queue(self.store, config)

        self.assertEqual(report["forwarded"], 1)
        self.assertEqual(self.store.get_forwarding_status()["forwarded"], 1)
        event = self.store.search_events(
            start_time=None,
            end_time=None,
            category=None,
            severity=None,
            text=None,
            limit=10,
        )[0]
        self.assertEqual(event.id, event_id)

    def test_search_returns_local_results_when_splunk_is_unavailable(self):
        from actions import search_logs

        self.store.add_event(self.make_event("local match"))
        with (
            patch.object(search_logs, "get_default_log_store", return_value=self.store),
            patch.object(search_logs, "get_splunk_config", return_value=self.config),
            patch.object(
                search_logs.SplunkClient,
                "search_events",
                side_effect=self.SplunkError("Splunk search unavailable."),
            ),
        ):
            result = json.loads(search_logs.search_logs({"text": "local"}))

        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["source"], "local")
        self.assertIn("warning", result)


if __name__ == "__main__":
    unittest.main()
