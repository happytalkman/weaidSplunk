import json

from actions.search_logs import search_logs
from core.log_capture import get_default_log_store


_FILTER_FIELDS = ("start_time", "end_time", "category", "severity", "text", "limit")


def manage_saved_searches(parameters: dict, player=None) -> str:
    if not isinstance(parameters, dict):
        return json.dumps({"error": "parameters must be an object."})

    action = parameters.get("action")
    if action not in {"list", "save", "run"}:
        return json.dumps(
            {"error": "action must be one of: list, save, run."},
            ensure_ascii=False,
        )

    store = get_default_log_store()
    if action == "list":
        searches = store.list_saved_searches(limit=50)
        if not searches:
            return "There are no saved searches."
        names = ", ".join(item["name"] for item in searches)
        return f"Saved searches ({len(searches)}): {names}."

    name = parameters.get("name")
    if not isinstance(name, str) or not name.strip():
        return json.dumps({"error": "name is required."}, ensure_ascii=False)
    name = name.strip()

    if action == "save":
        filters = {
            key: parameters[key]
            for key in _FILTER_FIELDS
            if key in parameters
        }
        try:
            store.save_saved_search(name, filters)
        except ValueError as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)
        return f"Saved search '{name}'."

    if action == "run":
        saved = store.get_saved_search(name)
        if saved is None:
            return json.dumps({"error": f"Saved search '{name}' was not found."}, ensure_ascii=False)
        result = search_logs(saved["parameters"], player=player)
        try:
            response = json.loads(result)
        except json.JSONDecodeError:
            return result
        if isinstance(response, dict):
            response["saved_search"] = saved["name"]
            return json.dumps(response, ensure_ascii=False)
        return result

    return json.dumps({"error": "unsupported action."}, ensure_ascii=False)


TOOL = {
    "name": "manage_saved_searches",
    "description": (
        "Manage local Splunk-style saved searches: list them, save a bounded search "
        "using the supported log filters, or run one by name. Saving never executes "
        "arbitrary SPL or SQL; running uses the same local-first search as search_logs."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["list", "save", "run"],
                "description": "List, save, or run a saved search.",
            },
            "name": {"type": "STRING", "description": "Name of the saved search."},
            "start_time": {"type": "STRING", "description": "Inclusive ISO-8601 timestamp with timezone."},
            "end_time": {"type": "STRING", "description": "Inclusive ISO-8601 timestamp with timezone."},
            "category": {
                "type": "STRING",
                "enum": ["conversation", "tool", "system", "monitor"],
            },
            "severity": {"type": "STRING", "enum": ["info", "error"]},
            "text": {"type": "STRING", "description": "Text to find in event details (max 256 characters)."},
            "limit": {"type": "INTEGER", "description": "Maximum events to return (1-200; default 50)."},
        },
        "required": ["action"],
    },
    "handler": manage_saved_searches,
}
