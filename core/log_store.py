import json
import math
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


_MAX_SEARCH_LIMIT = 200
_MAX_METRIC_SEARCH_LIMIT = 10_000
_SYSTEM_METRIC_FIELDS = frozenset(
    {"cpu_percent", "ram_percent", "cpu_temp_c", "gpu_percent"}
)
_SYSTEM_PERCENT_FIELDS = frozenset({"cpu_percent", "ram_percent", "gpu_percent"})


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


@dataclass(frozen=True)
class SystemMetricSample:
    timestamp: datetime
    metrics: dict[str, float | None]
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
                CREATE TABLE IF NOT EXISTS log_forward_state (
                    event_id INTEGER PRIMARY KEY,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'forwarded', 'failed')),
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    retry_at TEXT NOT NULL,
                    error_code TEXT,
                    FOREIGN KEY(event_id) REFERENCES log_events(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_log_forward_pending
                    ON log_forward_state(status, retry_at, event_id);
                CREATE TABLE IF NOT EXISTS system_metric_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    metrics TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_system_metric_samples_timestamp
                    ON system_metric_samples(timestamp);
                CREATE TABLE IF NOT EXISTS saved_log_searches (
                    name TEXT PRIMARY KEY COLLATE NOCASE,
                    parameters TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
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

    def add_event(self, event: LogEvent, *, queue_for_forwarding: bool = False) -> int:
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
            event_id = int(cursor.lastrowid)
            if queue_for_forwarding:
                connection.execute(
                    """
                    INSERT INTO log_forward_state (event_id, status, retry_at)
                    VALUES (?, 'pending', ?)
                    """,
                    (event_id, self._timestamp(datetime.now(timezone.utc))),
                )
            return event_id

    @staticmethod
    def _validate_system_metrics(metrics: Mapping[str, object]) -> dict[str, float | None]:
        if not isinstance(metrics, Mapping) or not metrics:
            raise ValueError("metrics must be a non-empty object.")
        if set(metrics) - _SYSTEM_METRIC_FIELDS:
            raise ValueError("metrics contains an unsupported field.")

        normalized: dict[str, float | None] = {}
        for field, value in metrics.items():
            if value is None:
                normalized[field] = None
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{field} must be a finite number or null.")
            number = float(value)
            if not math.isfinite(number):
                raise ValueError(f"{field} must be a finite number or null.")
            if field in _SYSTEM_PERCENT_FIELDS and not 0 <= number <= 100:
                raise ValueError(f"{field} must be between 0 and 100.")
            normalized[field] = number
        return normalized

    def add_system_metric_sample(
        self,
        *,
        timestamp: datetime,
        metrics: Mapping[str, object],
    ) -> int:
        normalized = self._validate_system_metrics(metrics)
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO system_metric_samples (timestamp, metrics)
                VALUES (?, ?)
                """,
                (
                    self._timestamp(timestamp),
                    json.dumps(normalized, separators=(",", ":"), allow_nan=False),
                ),
            )
            return int(cursor.lastrowid)

    def search_system_metric_samples(
        self,
        *,
        start_time: datetime | None,
        end_time: datetime | None,
        limit: int = _MAX_METRIC_SEARCH_LIMIT,
    ) -> list[SystemMetricSample]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        if start_time and end_time and self._normalize_time(start_time) > self._normalize_time(end_time):
            raise ValueError("start_time must not be after end_time.")

        clauses = []
        params: list[Any] = []
        if start_time is not None:
            clauses.append("timestamp >= ?")
            params.append(self._timestamp(start_time))
        if end_time is not None:
            clauses.append("timestamp <= ?")
            params.append(self._timestamp(end_time))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(min(limit, _MAX_METRIC_SEARCH_LIMIT))
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT id, timestamp, metrics
                FROM system_metric_samples
                {where}
                ORDER BY timestamp ASC, id ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [
            SystemMetricSample(
                id=row["id"],
                timestamp=datetime.fromisoformat(row["timestamp"]),
                metrics=json.loads(row["metrics"]),
            )
            for row in rows
        ]

    def count_system_metric_samples(
        self,
        *,
        start_time: datetime | None,
        end_time: datetime | None,
    ) -> int:
        if start_time and end_time and self._normalize_time(start_time) > self._normalize_time(end_time):
            raise ValueError("start_time must not be after end_time.")

        clauses = []
        params: list[Any] = []
        if start_time is not None:
            clauses.append("timestamp >= ?")
            params.append(self._timestamp(start_time))
        if end_time is not None:
            clauses.append("timestamp <= ?")
            params.append(self._timestamp(end_time))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connection() as connection:
            row = connection.execute(
                f"SELECT COUNT(*) AS total FROM system_metric_samples {where}",
                params,
            ).fetchone()
        return int(row["total"])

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

    def list_pending_forward_events(
        self,
        *,
        now: datetime,
        limit: int = 100,
    ) -> list[tuple[LogEvent, int]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT e.id, e.timestamp, e.category, e.event_name, e.source,
                       e.severity, e.message, e.metadata, q.attempt_count
                FROM log_forward_state AS q
                JOIN log_events AS e ON e.id = q.event_id
                WHERE q.status = 'pending'
                  AND q.attempt_count < 5
                  AND q.retry_at <= ?
                ORDER BY q.event_id
                LIMIT ?
                """,
                (self._timestamp(now), min(limit, 100)),
            ).fetchall()
        return [(self._from_row(row), row["attempt_count"]) for row in rows]

    def mark_forwarded(self, event_id: int) -> None:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE log_forward_state
                SET status = 'forwarded', retry_at = ?, error_code = NULL
                WHERE event_id = ?
                """,
                (self._timestamp(datetime.now(timezone.utc)), event_id),
            )
            if cursor.rowcount != 1:
                raise LookupError(f"forwarding state not found for event {event_id}")

    def mark_forward_retry(
        self,
        event_id: int,
        *,
        retry_at: datetime,
        error_code: str,
    ) -> None:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE log_forward_state
                SET attempt_count = attempt_count + 1,
                    status = CASE WHEN attempt_count + 1 >= 5 THEN 'failed' ELSE 'pending' END,
                    retry_at = ?,
                    error_code = ?
                WHERE event_id = ? AND status = 'pending'
                """,
                (self._timestamp(retry_at), error_code[:80], event_id),
            )
            if cursor.rowcount != 1:
                raise LookupError(f"pending forwarding state not found for event {event_id}")

    def get_forwarding_status(self) -> dict[str, int]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS total FROM log_forward_state GROUP BY status"
            ).fetchall()
        counts = {"pending": 0, "failed": 0, "forwarded": 0}
        counts.update({row["status"]: row["total"] for row in rows})
        return counts

    @staticmethod
    def _saved_search_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "name": row["name"],
            "parameters": json.loads(row["parameters"]),
            "created_at": datetime.fromisoformat(row["created_at"]),
            "updated_at": datetime.fromisoformat(row["updated_at"]),
        }

    def save_saved_search(
        self,
        name: str,
        parameters: Mapping[str, object],
        *,
        now: datetime | None = None,
    ) -> None:
        from core.log_analytics import parse_filters

        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
            raise ValueError("name must contain 1 to 80 characters.")
        if not isinstance(parameters, Mapping):
            raise ValueError("parameters must be an object.")
        allowed_parameters = {
            "start_time", "end_time", "category", "severity", "text", "limit",
        }
        if set(parameters) - allowed_parameters:
            raise ValueError("parameters contain an unsupported filter.")

        filters, limit = parse_filters(parameters, default_limit=50)
        normalized_parameters = {**filters.as_scope(), "limit": limit}
        timestamp = self._timestamp(now or datetime.now(timezone.utc))
        try:
            serialized_parameters = json.dumps(
                normalized_parameters,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("parameters must contain only supported search filters.") from exc

        with self._connection() as connection:
            try:
                connection.execute(
                    """
                    INSERT INTO saved_log_searches
                        (name, parameters, created_at, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (name.strip(), serialized_parameters, timestamp, timestamp),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"saved search '{name.strip()}' already exists.") from exc

    def get_saved_search(self, name: str) -> dict[str, Any] | None:
        if not isinstance(name, str) or not name.strip():
            return None
        with self._connection() as connection:
            row = connection.execute(
                "SELECT name, parameters, created_at, updated_at "
                "FROM saved_log_searches WHERE name = ?",
                (name.strip(),),
            ).fetchone()
        return self._saved_search_from_row(row) if row is not None else None

    def list_saved_searches(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100.")
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT name, parameters, created_at, updated_at
                FROM saved_log_searches
                ORDER BY name COLLATE NOCASE
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._saved_search_from_row(row) for row in rows]

    def delete_saved_search(self, name: str) -> bool:
        if not isinstance(name, str) or not name.strip():
            return False
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM saved_log_searches WHERE name = ?",
                (name.strip(),),
            )
            return cursor.rowcount == 1

    def clear_events(self) -> int:
        with self._connection() as connection:
            cursor = connection.execute("DELETE FROM log_events")
            return cursor.rowcount

    def clear_local_data(self) -> int:
        with self._connection() as connection:
            events = connection.execute("DELETE FROM log_events").rowcount
            samples = connection.execute("DELETE FROM system_metric_samples").rowcount
            return events + samples

    def prune_before(self, cutoff: datetime) -> int:
        with self._connection() as connection:
            events = connection.execute(
                "DELETE FROM log_events WHERE timestamp < ?",
                (self._timestamp(cutoff),),
            ).rowcount
            samples = connection.execute(
                "DELETE FROM system_metric_samples WHERE timestamp < ?",
                (self._timestamp(cutoff),),
            ).rowcount
            return events + samples
