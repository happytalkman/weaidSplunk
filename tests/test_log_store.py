import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


class LogStoreTests(unittest.TestCase):
    def setUp(self):
        try:
            from core.log_store import LogEvent, LogStore
        except ModuleNotFoundError as exc:
            self.fail(f"core.log_store is not implemented: {exc}")

        self.LogEvent = LogEvent
        self.LogStore = LogStore
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = LogStore(Path(self.temp_dir.name) / "events.sqlite3")

    def make_event(self, *, timestamp=None, category="tool", message="ok", metadata=None):
        return self.LogEvent(
            timestamp=timestamp or datetime.now(timezone.utc),
            category=category,
            event_name="test_event",
            source="jarvis",
            severity="info",
            message=message,
            metadata=metadata or {},
        )

    def test_event_round_trip_json_metadata(self):
        event_id = self.store.add_event(
            self.make_event(metadata={"count": 3, "nested": {"ok": True}})
        )

        result = self.store.search_events(
            start_time=None,
            end_time=None,
            category=None,
            severity=None,
            text=None,
            limit=10,
        )

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].id, event_id)
        self.assertEqual(result[0].metadata, {"count": 3, "nested": {"ok": True}})

    def test_search_filters_by_category_and_time(self):
        now = datetime.now(timezone.utc)
        self.store.add_event(self.make_event(timestamp=now - timedelta(days=2), message="old"))
        self.store.add_event(self.make_event(timestamp=now, category="monitor", message="middle"))
        self.store.add_event(self.make_event(timestamp=now + timedelta(days=2), message="future"))

        result = self.store.search_events(
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(hours=1),
            category="monitor",
            severity=None,
            text=None,
            limit=10,
        )

        self.assertEqual([event.message for event in result], ["middle"])

    def test_search_text_is_parameterized(self):
        self.store.add_event(self.make_event(message="needle%_literal"))
        self.store.add_event(self.make_event(message="needleZZliteral"))

        result = self.store.search_events(
            start_time=None,
            end_time=None,
            category=None,
            severity=None,
            text="needle%_literal",
            limit=10,
        )

        self.assertEqual([event.message for event in result], ["needle%_literal"])

    def test_search_caps_limit(self):
        now = datetime.now(timezone.utc)
        for index in range(205):
            self.store.add_event(
                self.make_event(timestamp=now + timedelta(seconds=index), message=str(index))
            )

        result = self.store.search_events(
            start_time=None,
            end_time=None,
            category=None,
            severity=None,
            text=None,
            limit=1000,
        )

        self.assertEqual(len(result), 200)

    def test_clear_events_removes_local_rows(self):
        self.store.add_event(self.make_event())

        removed = self.store.clear_events()

        self.assertEqual(removed, 1)
        self.assertEqual(
            self.store.search_events(
                start_time=None,
                end_time=None,
                category=None,
                severity=None,
                text=None,
                limit=10,
            ),
            [],
        )

    def test_prune_before_keeps_newer_events(self):
        now = datetime.now(timezone.utc)
        self.store.add_event(self.make_event(timestamp=now - timedelta(days=31), message="old"))
        self.store.add_event(self.make_event(timestamp=now - timedelta(days=1), message="new"))

        removed = self.store.prune_before(now - timedelta(days=30))

        self.assertEqual(removed, 1)
        remaining = self.store.search_events(
            start_time=None,
            end_time=None,
            category=None,
            severity=None,
            text=None,
            limit=10,
        )
        self.assertEqual([event.message for event in remaining], ["new"])

    def test_database_file_is_released_after_operation(self):
        temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        database_path = Path(temp_dir.name) / "events.sqlite3"
        store = self.LogStore(database_path)
        store.add_event(self.make_event())

        temp_dir.cleanup()

        self.assertFalse(database_path.exists())

    def test_saved_search_round_trips_validated_filters(self):
        parameters = {"severity": "error", "text": "disk full", "limit": 20}
        self.store.save_saved_search("Disk errors", parameters)

        reopened = self.LogStore(self.store.path)
        saved = reopened.get_saved_search("Disk errors")

        self.assertEqual(
            saved["parameters"],
            {
                "start_time": None,
                "end_time": None,
                "category": None,
                "severity": "error",
                "text": "disk full",
                "limit": 20,
            },
        )
        self.assertEqual([item["name"] for item in reopened.list_saved_searches()], ["Disk errors"])

    def test_saved_search_rejects_duplicate_names_and_unsupported_filters(self):
        self.store.save_saved_search("Disk errors", {"severity": "error"})

        with self.assertRaisesRegex(ValueError, "already exists"):
            self.store.save_saved_search("disk errors", {"severity": "info"})
        with self.assertRaisesRegex(ValueError, "unsupported"):
            self.store.save_saved_search("Unsafe search", {"spl": "delete *"})

        self.assertEqual(self.store.get_saved_search("Disk errors")["parameters"]["severity"], "error")
        self.assertIsNone(self.store.get_saved_search("Unsafe search"))

    def test_deleting_saved_search_does_not_remove_log_events(self):
        self.store.add_event(self.make_event(message="keep log"))
        self.store.save_saved_search("Disk errors", {"severity": "error"})

        self.assertTrue(self.store.delete_saved_search("Disk errors"))
        self.assertFalse(self.store.delete_saved_search("Disk errors"))
        self.assertEqual(
            [
                event.message
                for event in self.store.search_events(
                    start_time=None,
                    end_time=None,
                    category=None,
                    severity=None,
                    text=None,
                    limit=10,
                )
            ],
            ["keep log"],
        )

    def test_metric_sample_count_uses_time_bounds_without_loading_samples(self):
        now = datetime.now(timezone.utc)
        for timestamp in (
            now - timedelta(hours=1),
            now,
            now + timedelta(hours=1),
        ):
            self.store.add_system_metric_sample(
                timestamp=timestamp,
                metrics={"cpu_percent": 20},
            )

        count = self.store.count_system_metric_samples(
            start_time=now - timedelta(minutes=1),
            end_time=now,
        )

        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
