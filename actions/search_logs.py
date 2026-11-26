import json

from core.log_analytics import parse_filters
from core.log_capture import get_default_log_store
from core.splunk_client import SplunkClient, SplunkError, get_splunk_config


def _serialize_event(event, record_source: str) -> dict:
    return {
        "id": event.id,
        "timestamp": event.timestamp.isoformat(),
        "category": event.category,
        "event_name": event.event_name,
        "source": record_source,
        "event_source": event.metadata.get("event_source", event.source),
        "severity": event.severity,
        "message": event.message,
        "metadata": event.metadata,
    }


def search_logs(parameters: dict, player=None) -> str:
    try:
        filters, limit = parse_filters(
            parameters if parameters is not None else {},
            default_limit=50,
        )
    except ValueError as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)

    store = get_default_log_store()
    events = store.search_events(
        start_time=filters.start_time,
        end_time=filters.end_time,
        category=filters.category,
        severity=filters.severity,
        text=filters.text,
        limit=limit,
    )
    source_events = [("local", event) for event in events]
    sources = ["local"]
    warning = None
    try:
        config = get_splunk_config()
        if config is not None:
            sources.append("splunk")
            remote_events = SplunkClient(config).search_events(
                start_time=filters.start_time,
                end_time=filters.end_time,
                category=filters.category,
                severity=filters.severity,
                text=filters.text,
                limit=limit,
            )
            source_events.extend(("splunk", event) for event in remote_events)
    except (SplunkError, ValueError):
        warning = "Splunk search unavailable; results include local logs only."

    source_events.sort(key=lambda pair: pair[1].timestamp, reverse=True)
    results = [
        _serialize_event(event, record_source)
        for record_source, event in source_events[:limit]
    ]
    response = {
        "scope": {**filters.as_scope(), "limit": limit, "sources": sources},
        "results": results,
        "message": (
            f"Found {len(results)} matching log event(s)."
            if results
            else "No matching log events found."
        ),
    }
    if warning:
        response["warning"] = warning
    return json.dumps(response, ensure_ascii=False)


TOOL = {
    "name": "search_logs",
    "description": (
        "Search local Jarvis activity logs and, when configured, matching Splunk data "
        "by time range, category, severity, or text. Returns at most 200 source-labelled "
        "events with the applied search scope."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "start_time": {"type": "STRING", "description": "Inclusive ISO-8601 timestamp with timezone"},
            "end_time": {"type": "STRING", "description": "Inclusive ISO-8601 timestamp with timezone"},
            "category": {
                "type": "STRING",
                "enum": ["conversation", "tool", "system", "monitor"],
            },
            "severity": {"type": "STRING", "enum": ["info", "error"]},
            "text": {"type": "STRING", "description": "Text to find in event details (max 256 characters)"},
            "limit": {"type": "INTEGER", "description": "Maximum events to return (1-200; default 50)"},
        },
    },
    "handler": search_logs,
}
