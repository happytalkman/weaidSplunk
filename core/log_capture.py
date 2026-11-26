from datetime import datetime, timezone
from functools import lru_cache
from typing import Mapping

from core.log_store import LogEvent, LogStore


def _add_event(store: LogStore, event: LogEvent) -> int:
    from memory.config_manager import get_splunk_config

    config = get_splunk_config()
    return store.add_event(
        event,
        queue_for_forwarding=config.get("forwarding_enabled") is True,
    )


@lru_cache(maxsize=1)
def get_default_log_store() -> LogStore:
    from memory.memory_manager import MEMORY_PATH

    store = LogStore(MEMORY_PATH.with_name("logs.sqlite3"))
    from core.log_ui import prune_expired_events

    prune_expired_events(store)
    return store


def capture_session_summary(
    store: LogStore,
    summary: str,
    *,
    session_id: str | None,
) -> int:
    metadata = {"session_id": session_id} if session_id else {}
    return _add_event(
        store,
        LogEvent(
            timestamp=datetime.now(timezone.utc),
            category="conversation",
            event_name="session_summary",
            source="jarvis",
            severity="info",
            message=summary,
            metadata=metadata,
        )
    )


def capture_tool_event(
    store: LogStore,
    *,
    name: str,
    outcome: str,
    duration_ms: int,
) -> int:
    return _add_event(
        store,
        LogEvent(
            timestamp=datetime.now(timezone.utc),
            category="tool",
            event_name="tool_execution",
            source="jarvis",
            severity="error" if outcome == "failure" else "info",
            message=f"{name}: {outcome}",
            metadata={
                "tool_name": name,
                "outcome": outcome,
                "duration_ms": duration_ms,
            },
        )
    )


def capture_system_status(store: LogStore, metrics: Mapping[str, object]) -> int:
    return _add_event(
        store,
        LogEvent(
            timestamp=datetime.now(timezone.utc),
            category="system",
            event_name="system_status",
            source="jarvis",
            severity="info",
            message="System status snapshot",
            metadata=dict(metrics),
        )
    )


def capture_system_metrics(store: LogStore, metrics: Mapping[str, object]) -> int:
    return store.add_system_metric_sample(
        timestamp=datetime.now(timezone.utc),
        metrics=metrics,
    )


def capture_monitor_event(
    store: LogStore,
    *,
    topic: str,
    action: str,
    outcome: str,
) -> int:
    return _add_event(
        store,
        LogEvent(
            timestamp=datetime.now(timezone.utc),
            category="monitor",
            event_name="background_monitor",
            source="jarvis",
            severity="error" if outcome == "failed" else "info",
            message=outcome,
            metadata={"topic": topic, "action": action, "outcome": outcome},
        )
    )
