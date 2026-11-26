import json
import sqlite3
from collections.abc import Mapping

from core.log_capture import get_default_log_store
from core.system_analytics import analyze_system_metrics


def analyze_system_metrics_action(parameters: dict, player=None) -> str:
    if not isinstance(parameters, Mapping):
        parameters = {}
    window_minutes = parameters.get("window_minutes", 60)
    if (
        isinstance(window_minutes, bool)
        or not isinstance(window_minutes, int)
        or not 5 <= window_minutes <= 1440
    ):
        return json.dumps(
            {"error": "window_minutes must be an integer between 5 and 1440."},
            ensure_ascii=False,
        )
    try:
        report = analyze_system_metrics(
            get_default_log_store(),
            window_minutes=window_minutes,
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        return json.dumps(
            {"error": f"Local system analysis failed ({type(exc).__name__})."},
            ensure_ascii=False,
        )
    return json.dumps(report, ensure_ascii=False)


TOOL = {
    "name": "analyze_system_metrics",
    "description": (
        "Analyze local CPU, RAM, GPU, and CPU-temperature history. Report recent "
        "averages, peaks, trends, current threshold alerts, and cautious estimates "
        "of when a rising metric could reach its configured threshold. Use when the "
        "user asks about system health, recent load, trends, or likely resource issues. "
        "Forecasts require enough recent samples and are estimates, not guarantees."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "window_minutes": {
                "type": "INTEGER",
                "description": "History window in minutes (5-1440; default 60).",
            },
        },
    },
    "handler": analyze_system_metrics_action,
}
