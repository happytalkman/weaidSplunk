import json

from core.log_analytics import parse_filters
from core.log_capture import get_default_log_store


def _serialize_event(event) -> dict:
    return {
        "id": event.id,
        "timestamp": event.timestamp.isoformat(),
        "category": event.category,
        "event_name": event.event_name,
        "source": event.source,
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

    events = get_default_log_store().search_events(
        start_time=filters.start_time,
        end_time=filters.end_time,
        category=filters.category,
        severity=filters.severity,
        text=filters.text,
        limit=limit,
    )
    results = [_serialize_event(event) for event in events]
    response = {
        "scope": {**filters.as_scope(), "limit": limit},
        "results": results,
        "message": (
            f"Found {len(results)} matching log event(s)."
            if results
            else "No matching log events found."
        ),
    }
    return json.dumps(response, ensure_ascii=False)


TOOL = {
    "name": "search_logs",
    "description": (
        "Search locally stored Jarvis activity logs by time range, category, severity, "
        "or text. Returns at most 200 matching events with the applied search scope."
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
