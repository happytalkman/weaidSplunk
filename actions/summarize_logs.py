import json

from core.log_analytics import parse_filters
from core.log_capture import get_default_log_store


def summarize_logs(parameters: dict, player=None) -> str:
    try:
        filters, _ = parse_filters(
            parameters if parameters is not None else {},
            default_limit=50,
        )
    except ValueError as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)

    summary = get_default_log_store().aggregate_events(
        start_time=filters.start_time,
        end_time=filters.end_time,
        category=filters.category,
        severity=filters.severity,
        text=filters.text,
    )
    response = {
        "scope": filters.as_scope(),
        "summary": summary,
        "message": (
            f"Summarized {summary['total_events']} matching log event(s)."
            if summary["total_events"]
            else "No matching log events found."
        ),
    }
    return json.dumps(response, ensure_ascii=False)


TOOL = {
    "name": "summarize_logs",
    "description": (
        "Summarize locally stored Jarvis activity logs by time range, category, "
        "severity, or text. Counts include every matching event, not just a result page."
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
        },
    },
    "handler": summarize_logs,
}
