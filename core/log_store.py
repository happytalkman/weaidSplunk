import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


_MAX_SEARCH_LIMIT = 200


@dataclass(frozen=True)
class LogEvent:
    timestamp: datetime
    category: str
    event_name: str
    source: str
    severity: str
    message: str
    metadata: dict[str, Any]
    id: int | None = None


class LogStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS log_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    category TEXT NOT NULL,
                    event_name TEXT NOT NULL,
                    source TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    message TEXT NOT NULL,
                    metadata TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_log_events_timestamp
                    ON log_events(timestamp);
                CREATE INDEX IF NOT EXISTS idx_log_events_category_timestamp
                    ON log_events(category, timestamp);
                """
            )

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _normalize_time(value: datetime) -> datetime:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @classmethod
    def _timestamp(cls, value: datetime) -> str:
        return cls._normalize_time(value).isoformat(timespec="microseconds")

    @staticmethod
    def _from_row(row: sqlite3.Row) -> LogEvent:
        return LogEvent(
            id=row["id"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            category=row["category"],
            event_name=row["event_name"],
            source=row["source"],
            severity=row["severity"],
            message=row["message"],
            metadata=json.loads(row["metadata"]),
        )

    @classmethod
    def _build_filter(
        cls,
        *,
        start_time: datetime | None,
        end_time: datetime | None,
        category: str | None,
        severity: str | None,
        text: str | None,
    ) -> tuple[str, list[Any]]:
        clauses = []
        params: list[Any] = []
        if start_time is not None:
            clauses.append("timestamp >= ?")
            params.append(cls._timestamp(start_time))
        if end_time is not None:
            clauses.append("timestamp <= ?")
            params.append(cls._timestamp(end_time))
        if category is not None:
            clauses.append("category = ?")
            params.append(category)
        if severity is not None:
            clauses.append("severity = ?")
            params.append(severity)
        if text:
            escaped_text = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped_text}%"
            clauses.append(
                "(event_name LIKE ? ESCAPE '\\' OR source LIKE ? ESCAPE '\\' "
                "OR severity LIKE ? ESCAPE '\\' OR message LIKE ? ESCAPE '\\' "
                "OR metadata LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern] * 5)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def add_event(self, event: LogEvent) -> int:
        metadata = json.dumps(event.metadata, ensure_ascii=False, separators=(",", ":"))
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO log_events
                    (timestamp, category, event_name, source, severity, message, metadata)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self._timestamp(event.timestamp),
                    event.category,
                    event.event_name,
                    event.source,
                    event.severity,
                    event.message,
                    metadata,
                ),
            )
            return int(cursor.lastrowid)

    def search_events(
        self,
        *,
        start_time: datetime | None,
        end_time: datetime | None,
        category: str | None,
        severity: str | None,
        text: str | None,
        limit: int = _MAX_SEARCH_LIMIT,
    ) -> list[LogEvent]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if start_time and end_time and self._normalize_time(start_time) > self._normalize_time(end_time):
            raise ValueError("start_time must not be after end_time")

        where, params = self._build_filter(
            start_time=start_time,
            end_time=end_time,
            category=category,
            severity=severity,
            text=text,
        )
        params.append(min(limit, _MAX_SEARCH_LIMIT))
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT id, timestamp, category, event_name, source, severity, message, metadata
                FROM log_events
                {where}
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def aggregate_events(
        self,
        *,
        start_time: datetime | None,
        end_time: datetime | None,
        category: str | None,
        severity: str | None,
        text: str | None,
    ) -> dict[str, object]:
        if start_time and end_time and self._normalize_time(start_time) > self._normalize_time(end_time):
            raise ValueError("start_time must not be after end_time")

        where, params = self._build_filter(
            start_time=start_time,
            end_time=end_time,
            category=category,
            severity=severity,
            text=text,
        )
        with self._connection() as connection:
            count_row = connection.execute(
                f"SELECT COUNT(*) AS total, MIN(timestamp) AS first, MAX(timestamp) AS last "
                f"FROM log_events {where}",
                params,
            ).fetchone()
            grouped_rows = connection.execute(
                f"""
                SELECT category, severity, event_name, COUNT(*) AS total
                FROM log_events
                {where}
                GROUP BY category, severity, event_name
                """,
                params,
            ).fetchall()

        by_category: dict[str, int] = {}
        by_severity: dict[str, int] = {}
        by_event_name: dict[str, int] = {}
        for row in grouped_rows:
            by_category[row["category"]] = by_category.get(row["category"], 0) + row["total"]
            by_severity[row["severity"]] = by_severity.get(row["severity"], 0) + row["total"]
            by_event_name[row["event_name"]] = (
                by_event_name.get(row["event_name"], 0) + row["total"]
            )

        return {
            "total_events": count_row["total"],
            "by_category": by_category,
            "by_severity": by_severity,
            "by_event_name": by_event_name,
            "first_timestamp": count_row["first"],
            "last_timestamp": count_row["last"],
        }

    def clear_events(self) -> int:
        with self._connection() as connection:
            cursor = connection.execute("DELETE FROM log_events")
            return cursor.rowcount

    def prune_before(self, cutoff: datetime) -> int:
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM log_events WHERE timestamp < ?",
                (self._timestamp(cutoff),),
            )
            return cursor.rowcount
