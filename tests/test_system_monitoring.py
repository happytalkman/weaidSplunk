import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


class SystemMonitoringTests(unittest.TestCase):
    def setUp(self):
        from core.log_store import LogStore

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = LogStore(Path(self.temp_dir.name) / "monitor.sqlite3")

    def test_metric_history_is_time_bounded_and_ordered(self):
        now = datetime.now(timezone.utc)
        self.store.add_system_metric_sample(
            timestamp=now - timedelta(minutes=2),
            metrics={"cpu_percent": 20.0},
        )
        self.store.add_system_metric_sample(
            timestamp=now - timedelta(minutes=1),
            metrics={"cpu_percent": 40.0},
        )
        self.store.add_system_metric_sample(
            timestamp=now + timedelta(minutes=1),
            metrics={"cpu_percent": 80.0},
        )

        samples = self.store.search_system_metric_samples(
            start_time=now - timedelta(minutes=1, seconds=1),
            end_time=now,
            limit=10,
        )

        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].metrics["cpu_percent"], 40.0)

    def test_metric_samples_are_pruned_with_local_events(self):
        now = datetime.now(timezone.utc)
        self.store.add_system_metric_sample(
            timestamp=now - timedelta(days=31),
            metrics={"cpu_percent": 20.0},
        )
        self.store.add_system_metric_sample(
            timestamp=now - timedelta(days=1),
            metrics={"cpu_percent": 40.0},
        )

        removed = self.store.prune_before(now - timedelta(days=30))

        self.assertEqual(removed, 1)
        remaining = self.store.search_system_metric_samples(
            start_time=now - timedelta(days=30),
            end_time=now,
            limit=10,
        )
        self.assertEqual([sample.metrics["cpu_percent"] for sample in remaining], [40.0])

    def test_capture_system_metrics_persists_a_local_sample(self):
        from core.log_capture import capture_system_metrics

        capture_system_metrics(
            self.store,
            {
                "cpu_percent": 28.5,
                "ram_percent": 51.0,
                "cpu_temp_c": None,
                "gpu_percent": 12.0,
            },
        )

        samples = self.store.search_system_metric_samples(
            start_time=datetime.now(timezone.utc) - timedelta(minutes=1),
            end_time=datetime.now(timezone.utc),
            limit=10,
        )
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].metrics["cpu_percent"], 28.5)
        self.assertIsNone(samples[0].metrics["cpu_temp_c"])

    def test_trend_analysis_estimates_rising_cpu_threshold_crossing(self):
        from core.system_analytics import analyze_system_metrics

        end = datetime.now(timezone.utc)
        for index in range(31):
            self.store.add_system_metric_sample(
                timestamp=end - timedelta(seconds=(30 - index) * 10),
                metrics={
                    "cpu_percent": 40.0 + index * (40.0 / 30),
                    "ram_percent": 50.0,
                    "cpu_temp_c": None,
                    "gpu_percent": None,
                },
            )

        report = analyze_system_metrics(
            self.store,
            window_minutes=10,
            now=end,
        )

        cpu = report["metrics"]["cpu_percent"]
        self.assertEqual(report["sample_count"], 31)
        self.assertEqual(cpu["trend"], "rising")
        self.assertAlmostEqual(cpu["current"], 80.0)
        self.assertAlmostEqual(report["forecasts"][0]["minutes_to_threshold"], 1.25, places=1)
        self.assertEqual(report["forecasts"][0]["metric"], "cpu_percent")

    def test_trend_analysis_counts_recorded_threshold_breaches(self):
        from core.system_analytics import analyze_system_metrics

        end = datetime.now(timezone.utc)
        for index, value in enumerate((85.0, 91.0, 92.0)):
            self.store.add_system_metric_sample(
                timestamp=end - timedelta(seconds=(2 - index) * 10),
                metrics={"cpu_percent": value},
            )

        report = analyze_system_metrics(self.store, window_minutes=10, now=end)
        cpu = report["metrics"]["cpu_percent"]

        self.assertEqual(cpu["threshold_breach_count"], 2)
        self.assertEqual(cpu["last_threshold_breach"], end.isoformat())
        self.assertEqual(report["alerts"][0]["current"], 92.0)

    def test_trend_analysis_does_not_forecast_from_sparse_history(self):
        from core.system_analytics import analyze_system_metrics

        end = datetime.now(timezone.utc)
        for index in range(3):
            self.store.add_system_metric_sample(
                timestamp=end - timedelta(seconds=(2 - index) * 10),
                metrics={"cpu_percent": 50.0 + index * 10},
            )

        report = analyze_system_metrics(self.store, window_minutes=10, now=end)

        self.assertEqual(report["sample_count"], 3)
        self.assertEqual(report["forecasts"], [])
        self.assertIn("insufficient", report["history_status"])

    def test_trend_analysis_limits_forecasts_to_one_hour(self):
        from core.system_analytics import analyze_system_metrics

        end = datetime.now(timezone.utc)
        for index in range(31):
            self.store.add_system_metric_sample(
                timestamp=end - timedelta(seconds=(30 - index) * 10),
                metrics={"cpu_percent": 10.0 + index * (5.0 / 30)},
            )

        report = analyze_system_metrics(
            self.store,
            window_minutes=1440,
            now=end,
        )

        self.assertEqual(report["forecasts"], [])

    def test_voice_action_rejects_invalid_window(self):
        from actions.analyze_system_metrics import analyze_system_metrics_action

        result = json.loads(analyze_system_metrics_action({"window_minutes": 2}))

        self.assertIn("error", result)

    def test_voice_action_formats_scope_and_forecast_evidence(self):
        from core.system_analytics import format_system_analysis_result

        result = format_system_analysis_result(
            json.dumps(
                {
                    "window_minutes": 30,
                    "sample_count": 45,
                    "history_status": "ready",
                    "metrics": {
                        "cpu_percent": {
                            "current": 70.0,
                            "average": 52.0,
                            "trend": "rising",
                            "trend_per_minute": 2.0,
                            "threshold": 90.0,
                        }
                    },
                    "forecasts": [
                        {
                            "metric": "cpu_percent",
                            "minutes_to_threshold": 10.0,
                            "confidence": "medium",
                        }
                    ],
                    "alerts": [],
                    "limitations": "Linear estimates are not guarantees.",
                }
            )
        )

        self.assertIn("30-minute", result)
        self.assertIn("45", result)
        self.assertIn("10.0", result)
        self.assertIn("not guarantees", result)

    def test_empty_history_does_not_claim_there_is_no_forecast(self):
        from core.system_analytics import analyze_system_metrics, format_system_analysis_result

        report = analyze_system_metrics(
            self.store,
            window_minutes=60,
            now=datetime.now(timezone.utc),
        )
        content = format_system_analysis_result(json.dumps(report))

        self.assertIn("No metric samples", content)
        self.assertNotIn("No threshold crossing is projected", content)

    def test_system_monitor_returns_metrics_with_alert_check(self):
        from actions.system_monitor import SystemMonitor

        monitor = SystemMonitor()
        with (
            patch("actions.system_monitor.psutil.cpu_percent", return_value=42.0),
            patch("actions.system_monitor.psutil.virtual_memory") as memory,
            patch("actions.system_monitor._get_cpu_temp", return_value=55.0),
            patch("actions.system_monitor._get_gpu_usage", return_value=10.0),
        ):
            memory.return_value.percent = 50.0
            metrics, alert = monitor.check_with_metrics()

        self.assertEqual(metrics["cpu_percent"], 42.0)
        self.assertEqual(metrics["ram_percent"], 50.0)
        self.assertEqual(metrics["cpu_temp_c"], 55.0)
        self.assertEqual(metrics["gpu_percent"], 10.0)
        self.assertIsNone(alert)


if __name__ == "__main__":
    unittest.main()
