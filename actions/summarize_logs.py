import json

from core.log_analytics import parse_filters
from core.log_capture import get_default_log_store
from core.splunk_client import SplunkClient, SplunkError, get_splunk_config


def summarize_logs(parameters: dict, player=None) -> str:
    try:
        filters, _ = parse_filters(
            parameters if parameters is not None else {},
            default_limit=50,
        )
    except ValueError as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)

    store = get_default_log_store()
    summary = store.aggregate_events(
        start_time=filters.start_time,
        end_time=filters.end_time,
        category=filters.category,
        severity=filters.severity,
        text=filters.text,
    )
    source_summaries = {"local": summary}
    sources = ["local"]
    warning = None
    try:
        config = get_splunk_config()
        if config is not None:
            sources.append("splunk")
            source_summaries["splunk"] = SplunkClient(config).aggregate_events(
                start_time=filters.start_time,
                end_time=filters.end_time,
                category=filters.category,
                severity=filters.severity,
                text=filters.text,
            )
    except (SplunkError, ValueError):
        warning = "Splunk summary unavailable; counts include local logs only."

    response = {
        "scope": {**filters.as_scope(), "sources": sources},
        "summary": summary,
        "message": (
            f"Summarized {summary['total_events']} matching log event(s)."
            if summary["total_events"]
            else "No matching log events found."
        ),
    }
    if len(source_summaries) > 1:
        response["source_summaries"] = source_summaries
    if warning:
        response["warning"] = warning
    return json.dumps(response, ensure_ascii=False)


TOOL = {
    "name": "summarize_logs",
    "description": (
        "Summarize local Jarvis activity logs and, when configured, matching Splunk data "
        "by time range, category, severity, or text. Counts include every matching event, "
        "not just a result page."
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
