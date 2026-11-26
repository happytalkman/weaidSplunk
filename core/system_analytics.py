import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from core.log_store import LogStore, SystemMetricSample


DEFAULT_THRESHOLDS = {
    "cpu": 90.0,
    "ram": 90.0,
    "temp": 85.0,
    "gpu": 95.0,
}

_METRICS = (
    ("cpu_percent", "CPU usage", "cpu", "%"),
    ("ram_percent", "RAM usage", "ram", "%"),
    ("cpu_temp_c", "CPU temperature", "temp", "°C"),
    ("gpu_percent", "GPU usage", "gpu", "%"),
)
_MIN_FORECAST_SAMPLES = 12
_MIN_FORECAST_SPAN_MINUTES = 1.0
_MIN_FORECAST_R_SQUARED = 0.65
_FORECAST_HORIZON_MINUTES = 60
_MAX_ANALYSIS_MINUTES = 24 * 60


def _linear_fit(points: list[tuple[datetime, float]]) -> tuple[float, float]:
    origin = points[0][0]
    x_values = [(timestamp - origin).total_seconds() / 60 for timestamp, _ in points]
    y_values = [value for _, value in points]
    mean_x = sum(x_values) / len(x_values)
    mean_y = sum(y_values) / len(y_values)
    denominator = sum((x - mean_x) ** 2 for x in x_values)
    if denominator == 0:
        return 0.0, 0.0

    slope = sum(
        (x - mean_x) * (y - mean_y)
        for x, y in zip(x_values, y_values)
    ) / denominator
    intercept = mean_y - slope * mean_x
    residual_sum = sum(
        (y - (slope * x + intercept)) ** 2
        for x, y in zip(x_values, y_values)
    )
    total_sum = sum((y - mean_y) ** 2 for y in y_values)
    r_squared = 1.0 if total_sum == 0 else max(0.0, 1 - residual_sum / total_sum)
    return slope, r_squared


def analyze_system_metrics(
    store: LogStore,
    *,
    window_minutes: int = 60,
    now: datetime | None = None,
) -> dict[str, Any]:
    if (
        isinstance(window_minutes, bool)
        or not isinstance(window_minutes, int)
        or not 5 <= window_minutes <= _MAX_ANALYSIS_MINUTES
    ):
        raise ValueError("window_minutes must be an integer between 5 and 1440.")

    end_time = now or datetime.now(timezone.utc)
    if end_time.tzinfo is None or end_time.utcoffset() is None:
        raise ValueError("now must include a timezone.")
    end_time = end_time.astimezone(timezone.utc)
    start_time = end_time - timedelta(minutes=window_minutes)
    samples = store.search_system_metric_samples(
        start_time=start_time,
        end_time=end_time,
        limit=10_000,
    )

    report: dict[str, Any] = {
        "source": "local",
        "window_minutes": window_minutes,
        "forecast_horizon_minutes": _FORECAST_HORIZON_MINUTES,
        "sample_count": len(samples),
        "captured_from": samples[0].timestamp.isoformat() if samples else None,
        "captured_to": samples[-1].timestamp.isoformat() if samples else None,
        "history_status": "no_data",
        "metrics": {},
        "forecasts": [],
        "alerts": [],
        "limitations": (
            "Forecasts are linear estimates from recent samples, not guarantees; "
            "system load can change abruptly."
        ),
    }
    if not samples:
        return report

    duration_minutes = (
        samples[-1].timestamp - samples[0].timestamp
    ).total_seconds() / 60
    enough_history = (
        len(samples) >= _MIN_FORECAST_SAMPLES
        and duration_minutes >= _MIN_FORECAST_SPAN_MINUTES
    )
    report["history_status"] = "ready" if enough_history else "insufficient_history"

    for metric_key, label, threshold_key, unit in _METRICS:
        points = []
        for sample in samples:
            value = sample.metrics.get(metric_key)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
            ):
                continue
            points.append((sample.timestamp, float(value)))
        if not points:
            continue

        values = [value for _, value in points]
        current = values[-1]
        slope, r_squared = _linear_fit(points) if len(points) >= 2 else (0.0, 0.0)
        trend = "rising" if slope > 0.05 else "falling" if slope < -0.05 else "stable"
        metric_span_minutes = (
            points[-1][0] - points[0][0]
        ).total_seconds() / 60
        metric_history_enough = (
            len(points) >= _MIN_FORECAST_SAMPLES
            and metric_span_minutes >= _MIN_FORECAST_SPAN_MINUTES
        )
        threshold = DEFAULT_THRESHOLDS[threshold_key]
        breaches = [
            (timestamp, value)
            for timestamp, value in points
            if value >= threshold
        ]
        report["metrics"][metric_key] = {
            "label": label,
            "unit": unit,
            "current": round(current, 2),
            "average": round(sum(values) / len(values), 2),
            "minimum": round(min(values), 2),
            "maximum": round(max(values), 2),
            "trend": trend,
            "trend_per_minute": round(slope, 3),
            "threshold": threshold,
            "threshold_breach_count": len(breaches),
            "last_threshold_breach": (
                breaches[-1][0].isoformat() if breaches else None
            ),
            "fit_r_squared": round(r_squared, 3) if len(points) >= 2 else None,
        }

        if current >= threshold:
            report["alerts"].append(
                {
                    "metric": metric_key,
                    "current": round(current, 2),
                    "threshold": threshold,
                }
            )
        elif (
            metric_history_enough
            and slope > 0.05
            and r_squared >= _MIN_FORECAST_R_SQUARED
        ):
            minutes_to_threshold = (threshold - current) / slope
            if 0 < minutes_to_threshold <= _FORECAST_HORIZON_MINUTES:
                confidence = (
                    "high"
                    if r_squared >= 0.9 and len(points) >= 30
                    else "medium"
                    if r_squared >= 0.75 and len(points) >= 20
                    else "low"
                )
                report["forecasts"].append(
                    {
                        "metric": metric_key,
                        "threshold": threshold,
                        "minutes_to_threshold": round(minutes_to_threshold, 2),
                        "confidence": confidence,
                        "fit_r_squared": round(r_squared, 3),
                    }
                )

    if not report["metrics"]:
        report["history_status"] = "no_metric_values"
    return report


def format_system_analysis_result(result: str) -> str:
    try:
        report = json.loads(result)
    except (TypeError, json.JSONDecodeError):
        return result
    if not isinstance(report, dict):
        return result
    if report.get("error"):
        return f"System analysis failed: {report['error']}"

    window = report.get("window_minutes", 0)
    sample_count = report.get("sample_count", 0)
    lines = [f"Local system health — last {window}-minute window"]
    lines.append(f"Samples: {sample_count}; history: {report.get('history_status', 'unknown')}.")

    metrics = report.get("metrics")
    if isinstance(metrics, dict) and metrics:
        for key, values in metrics.items():
            if not isinstance(values, dict):
                continue
            lines.append(
                f"{values.get('label', key)}: now {values.get('current')} {values.get('unit', '')}; "
                f"average {values.get('average')}; range "
                f"{values.get('minimum')}–{values.get('maximum')}; "
                f"trend {values.get('trend')} ({values.get('trend_per_minute')} per minute); "
                f"threshold breaches {values.get('threshold_breach_count', 0)}."
            )
    else:
        lines.append("No metric samples were recorded in this time range.")

    alerts = report.get("alerts")
    if isinstance(alerts, list) and alerts:
        for alert in alerts:
            if isinstance(alert, dict):
                lines.append(
                    f"Threshold reached: {alert.get('metric')} is {alert.get('current')} "
                    f"(threshold {alert.get('threshold')})."
                )

    forecasts = report.get("forecasts")
    if isinstance(forecasts, list) and forecasts:
        for forecast in forecasts:
            if isinstance(forecast, dict):
                lines.append(
                    f"Estimate: {forecast.get('metric')} may reach "
                    f"{forecast.get('threshold')} in about "
                    f"{forecast.get('minutes_to_threshold')} minutes "
                    f"({forecast.get('confidence')} confidence)."
                )
    elif report.get("history_status") == "insufficient_history":
        lines.append("More samples are needed before a reliable trend estimate is available.")
    elif report.get("history_status") == "no_data":
        lines.append("No forecast is available until metric samples have been recorded.")
    elif report.get("history_status") == "no_metric_values":
        lines.append("No usable metric values are available for forecasting.")
    else:
        lines.append(
            "No threshold crossing is projected within the next "
            f"{report.get('forecast_horizon_minutes', 60)} minutes."
        )

    limitations = report.get("limitations")
    if limitations:
        lines.append(str(limitations))
    return "\n".join(lines)
