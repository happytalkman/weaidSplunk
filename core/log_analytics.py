from dataclasses import dataclass
from datetime import datetime
from typing import Mapping


_CATEGORIES = frozenset({"conversation", "tool", "system", "monitor"})
_SEVERITIES = frozenset({"info", "error"})
_MAX_LIMIT = 200
_MAX_TEXT_LENGTH = 256


@dataclass(frozen=True)
class SearchFilters:
    start_time: datetime | None
    end_time: datetime | None
    category: str | None
    severity: str | None
    text: str | None

    def as_scope(self) -> dict[str, str | None]:
        return {
            "start_time": self.start_time.isoformat() if self.start_time else None,
            "end_time": self.end_time.isoformat() if self.end_time else None,
            "category": self.category,
            "severity": self.severity,
            "text": self.text,
        }


def _parse_timestamp(value: object, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an ISO-8601 timestamp string.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp string.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone.")
    return parsed


def _parse_choice(value: object, field: str, choices: frozenset[str]) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value not in choices:
        allowed = ", ".join(sorted(choices))
        raise ValueError(f"{field} must be one of: {allowed}.")
    return value


def parse_filters(
    parameters: Mapping[str, object],
    *,
    default_limit: int,
) -> tuple[SearchFilters, int]:
    if not isinstance(parameters, Mapping):
        raise ValueError("parameters must be an object.")
    if (
        isinstance(default_limit, bool)
        or not isinstance(default_limit, int)
        or not 1 <= default_limit <= _MAX_LIMIT
    ):
        raise ValueError("default_limit must be an integer between 1 and 200.")

    start_time = _parse_timestamp(parameters.get("start_time"), "start_time")
    end_time = _parse_timestamp(parameters.get("end_time"), "end_time")
    if start_time and end_time and start_time > end_time:
        raise ValueError("start_time must not be after end_time.")

    category = _parse_choice(parameters.get("category"), "category", _CATEGORIES)
    severity = _parse_choice(parameters.get("severity"), "severity", _SEVERITIES)
    text_value = parameters.get("text")
    if text_value is not None and not isinstance(text_value, str):
        raise ValueError("text must be a string.")
    text = text_value.strip() if isinstance(text_value, str) else None
    if text and len(text) > _MAX_TEXT_LENGTH:
        raise ValueError(f"text must be at most {_MAX_TEXT_LENGTH} characters.")
    if not text:
        text = None

    limit_value = parameters.get("limit", default_limit)
    if isinstance(limit_value, bool) or not isinstance(limit_value, int):
        raise ValueError("limit must be an integer between 1 and 200.")
    if not 1 <= limit_value <= _MAX_LIMIT:
        raise ValueError("limit must be an integer between 1 and 200.")

    return (
        SearchFilters(
            start_time=start_time,
            end_time=end_time,
            category=category,
            severity=severity,
            text=text,
        ),
        limit_value,
    )
