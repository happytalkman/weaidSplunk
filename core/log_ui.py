from datetime import datetime, timedelta, timezone
import json
from typing import Callable

from core import confirm as confirm_gate
from core.log_store import LogEvent, LogStore


DEFAULT_LOG_RETENTION_DAYS = 30
_RECENT_LIMIT = 20
_RECENT_DISPLAY_LIMIT = 8
_MAX_MESSAGE_LENGTH = 240
_ACTION_RESULT_LIMIT = 10


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def prune_expired_events(
    store: LogStore,
    *,
    now: datetime | None = None,
) -> int:
    now = _utc(now or datetime.now(timezone.utc))
    cutoff = now - timedelta(days=DEFAULT_LOG_RETENTION_DAYS)
    return store.prune_before(cutoff)


def _serialize_event(event: LogEvent) -> dict[str, object]:
    return {
        "id": event.id,
        "timestamp": event.timestamp.isoformat(),
        "category": event.category,
        "event_name": event.event_name,
        "source": "local",
        "event_source": event.source,
        "severity": event.severity,
        "message": event.message[:_MAX_MESSAGE_LENGTH],
        "metadata": event.metadata,
    }


def build_recent_log_report(
    store: LogStore,
    *,
    now: datetime | None = None,
) -> dict[str, object]:
    end_time = _utc(now or datetime.now(timezone.utc))
    start_time = end_time - timedelta(days=DEFAULT_LOG_RETENTION_DAYS)
    prune_expired_events(store, now=end_time)
    events = store.search_events(
        start_time=start_time,
        end_time=end_time,
        category=None,
        severity=None,
        text=None,
        limit=_RECENT_LIMIT,
    )
    return {
        "scope": {
            "source": "local",
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat(),
            "limit": _RECENT_LIMIT,
        },
        "retention_days": DEFAULT_LOG_RETENTION_DAYS,
        "summary": store.aggregate_events(
            start_time=start_time,
            end_time=end_time,
            category=None,
            severity=None,
            text=None,
        ),
        "forwarding": store.get_forwarding_status(),
        "results": [_serialize_event(event) for event in events],
    }


def format_recent_log_report(report: dict[str, object]) -> str:
    scope = report["scope"]
    summary = report["summary"]
    forwarding = report["forwarding"]
    results = report["results"]
    lines = [
        f"Local activity — {report['retention_days']}-day retention",
        f"Scope: {scope['start_time']} to {scope['end_time']} (source: local, limit: {scope['limit']})",
        f"Matching events: {summary['total_events']}",
        f"Categories: {summary['by_category']}",
        f"Severity: {summary['by_severity']}",
        (
            "Forwarding status: "
            f"pending={forwarding['pending']}, failed={forwarding['failed']}, "
            f"forwarded={forwarding['forwarded']}"
        ),
    ]
    for event in results[:_RECENT_DISPLAY_LIMIT]:
        lines.append(
            f"[local] {event['timestamp']} {event['category']}/{event['severity']} "
            f"{event['event_name']}: {event['message']}"
        )
    if len(results) > _RECENT_DISPLAY_LIMIT:
        lines.append(
            f"Showing {_RECENT_DISPLAY_LIMIT} of {len(results)} returned events."
        )
    if not results:
        lines.append("No matching local log events.")
    return "\n".join(lines)


def format_log_action_result(result: str) -> str:
    try:
        payload = json.loads(result)
    except (TypeError, json.JSONDecodeError):
        return result
    if not isinstance(payload, dict):
        return result

    if "error" in payload:
        return f"Log query failed: {payload['error']}"

    scope = payload.get("scope")
    scope_parts = []
    if isinstance(scope, dict):
        for key in ("start_time", "end_time", "category", "severity", "text", "limit"):
            value = scope.get(key)
            if value is not None:
                scope_parts.append(f"{key}={value}")

    lines = ["Log query results"]
    lines.append(f"Scope: {', '.join(scope_parts) if scope_parts else 'all available logs'}")
    sources = scope.get("sources") if isinstance(scope, dict) else None
    if isinstance(sources, list):
        lines.append(f"Sources: {', '.join(str(source) for source in sources)}")
    warning = payload.get("warning")
    if warning:
        lines.append(f"Partial results: {warning}")

    results = payload.get("results")
    if isinstance(results, list):
        lines.append(f"Matching events returned: {len(results)}")
        for event in results[:_ACTION_RESULT_LIMIT]:
            if not isinstance(event, dict):
                continue
            message = event.get("message", "")
            if not isinstance(message, str):
                message = str(message)
            lines.append(
                f"[{event.get('source', 'unknown')}] {event.get('timestamp', '')} "
                f"{event.get('category', '')}/{event.get('severity', '')}: "
                f"{message[:_MAX_MESSAGE_LENGTH]}"
            )
        if len(results) > _ACTION_RESULT_LIMIT:
            lines.append(
                f"Showing {_ACTION_RESULT_LIMIT} of {len(results)} returned events."
            )
    else:
        source_summaries = payload.get("source_summaries")
        if isinstance(source_summaries, dict):
            summaries = source_summaries
        elif isinstance(payload.get("summary"), dict):
            summaries = {"local": payload["summary"]}
        else:
            summaries = {}
        for source, summary in summaries.items():
            if not isinstance(summary, dict):
                continue
            lines.extend(
                [
                    f"[{source}] Matching events: {summary.get('total_events', 0)}",
                    f"Categories: {summary.get('by_category', {})}",
                    f"Severity: {summary.get('by_severity', {})}",
                ]
            )

    message = payload.get("message")
    if message:
        lines.append(str(message))
    return "\n".join(lines)


def request_clear_local_logs(
    store: LogStore,
    *,
    on_cleared: Callable[[int], None] | None = None,
) -> str:
    def clear() -> str:
        removed = store.clear_local_data()
        if on_cleared:
            on_cleared(removed)
        return f"Cleared {removed} local record(s). Splunk data is unchanged."

    return confirm_gate.request(
        key="clear_local_logs",
        title="Clear local activity and metric history",
        detail=(
            "This permanently removes local activity events, system metric history, "
            "and unsent forwarding state. "
            "Already-forwarded remote Splunk data is not deleted or changed."
        ),
        run=clear,
    )
