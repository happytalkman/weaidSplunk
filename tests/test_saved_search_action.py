import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class SavedSearchActionTests(unittest.TestCase):
    def setUp(self):
        from actions.manage_saved_searches import manage_saved_searches
        from core.log_store import LogStore

        self.manage_saved_searches = manage_saved_searches
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = LogStore(Path(self.temp_dir.name) / "events.sqlite3")

    def run_action(self, parameters):
        with patch(
            "actions.manage_saved_searches.get_default_log_store",
            return_value=self.store,
        ):
            return self.manage_saved_searches(parameters)

    def test_voice_action_saves_and_lists_a_validated_search(self):
        saved = self.run_action(
            {
                "action": "save",
                "name": "Disk errors",
                "severity": "error",
                "text": "disk full",
            }
        )
        listed = self.run_action({"action": "list"})

        self.assertIn("Disk errors", saved)
        self.assertIn("Disk errors", listed)
        self.assertEqual(self.store.get_saved_search("Disk errors")["parameters"]["text"], "disk full")

    def test_voice_action_runs_saved_search_parameters(self):
        self.store.save_saved_search(
            "Disk errors",
            {"severity": "error", "text": "disk full", "limit": 20},
        )
        expected = self.store.get_saved_search("Disk errors")["parameters"]
        with (
            patch("actions.manage_saved_searches.get_default_log_store", return_value=self.store),
            patch(
                "actions.manage_saved_searches.search_logs",
                return_value=json.dumps({"message": "Found 1 matching log event(s).", "results": []}),
            ) as search,
        ):
            result = self.manage_saved_searches({"action": "run", "name": "Disk errors"})

        self.assertEqual(search.call_args.args[0], expected)
        self.assertIn("Found 1 matching", result)

    def test_voice_action_rejects_unknown_operation_and_duplicate_save(self):
        self.assertIn("error", self.run_action({"action": "delete", "name": "Disk errors"}))
        self.run_action({"action": "save", "name": "Disk errors", "severity": "error"})

        duplicate = self.run_action({"action": "save", "name": "Disk errors", "severity": "info"})

        self.assertIn("already exists", duplicate)
        self.assertEqual(self.store.get_saved_search("Disk errors")["parameters"]["severity"], "error")


if __name__ == "__main__":
    unittest.main()
