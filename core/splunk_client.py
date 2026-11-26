import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

import requests

from core.log_store import LogEvent, LogStore


_INDEX_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}$")
_ENV_REF_RE = re.compile(r"^env:([A-Za-z_][A-Za-z0-9_]*)$")
_MAX_ATTEMPTS = 5
_MAX_BATCH = 100
_TIMEOUT_SECONDS = 10


class SplunkError(RuntimeError):
    def __init__(self, message: str, code: str = "splunk_unavailable"):
        super().__init__(message)
        self.code = code


def _validate_endpoint(value: str, field: str, *, hec: bool = False) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} is required.")
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError(f"{field} must be an HTTP(S) URL without embedded credentials.")
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError(f"{field} must use HTTPS except for localhost.")
    if parsed.query or parsed.fragment:
        raise ValueError(f"{field} must not include a query or fragment.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"{field} contains an invalid port.") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ValueError(f"{field} contains an invalid port.")
    if hec and parsed.path.rstrip("/") not in {
        "/services/collector/event",
        "/services/collector",
    }:
        raise ValueError(f"{field} must point to a Splunk HEC collector endpoint.")


@dataclass(frozen=True)
class SplunkConfig:
    base_url: str
    hec_url: str
    token_secret_ref: str
    index: str = "main"
    forwarding_enabled: bool = False

    def __post_init__(self):
        _validate_endpoint(self.base_url, "base_url")
        _validate_endpoint(self.hec_url, "hec_url", hec=True)
        if not isinstance(self.index, str) or not _INDEX_RE.fullmatch(self.index):
            raise ValueError("index must be a valid Splunk index name.")
        if not isinstance(self.token_secret_ref, str) or not _ENV_REF_RE.fullmatch(
            self.token_secret_ref
        ):
            raise ValueError("token_secret_ref must use the env:VARIABLE_NAME format.")
        if not isinstance(self.forwarding_enabled, bool):
            raise ValueError("forwarding_enabled must be a boolean.")

    def to_public_dict(self) -> dict[str, object]:
        return {
            "base_url": self.base_url,
            "hec_url": self.hec_url,
            "index": self.index,
            "forwarding_enabled": self.forwarding_enabled,
        }


def get_splunk_config() -> SplunkConfig | None:
    from memory.config_manager import get_splunk_config as load_settings

    settings = load_settings()
    if not settings.get("base_url") and not settings.get("hec_url"):
        return None
    return SplunkConfig(
        base_url=settings.get("base_url", "").strip(),
        hec_url=settings.get("hec_url", "").strip(),
        token_secret_ref=settings.get("token_secret_ref", "").strip(),
        index=settings.get("index", "main").strip(),
        forwarding_enabled=settings.get("forwarding_enabled") is True,
    )


class SplunkClient:
    def __init__(self, config: SplunkConfig):
        self.config = config

    def _credential(self, key: str) -> str:
        match = _ENV_REF_RE.fullmatch(self.config.token_secret_ref)
        if match is None:
            raise SplunkError("Splunk credential reference is invalid.", "credentials_invalid")
        value = os.environ.get(match.group(1))
        if not value:
            raise SplunkError("Splunk credentials are not available.", "credentials_missing")
        try:
            credentials = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            raise SplunkError("Splunk credentials are not available.", "credentials_invalid") from None
        token = credentials.get(key) if isinstance(credentials, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise SplunkError("Splunk credentials are not available.", "credentials_missing")
        return token.strip()

    @staticmethod
    def _timestamp(value: datetime | None) -> str:
        if value is None:
            return "0"
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()

    def _search_base(
        self,
        *,
        category: str | None,
        severity: str | None,
        text: str | None,
    ) -> str:
        terms = [f"search index={self.config.index} sourcetype=jarvis:activity"]
        if category:
            terms.append(f'category="{category}"')
        if severity:
            terms.append(f'severity="{severity}"')
        if text:
            escaped = text.replace("\\", "\\\\").replace('"', '\\"')
            terms.append(f'"{escaped}"')
        return " ".join(terms)

    def _run_search(
        self,
        search: str,
        *,
        start_time: datetime | None,
        end_time: datetime | None,
    ):
        token = self._credential("search_token")
        try:
            response = requests.post(
                f"{self.config.base_url.rstrip('/')}/services/search/jobs/export",
                headers={"Authorization": f"Splunk {token}"},
                data={
                    "search": search,
                    "earliest_time": self._timestamp(start_time),
                    "latest_time": self._timestamp(end_time),
                    "output_mode": "json",
                },
                timeout=_TIMEOUT_SECONDS,
            )
        except requests.RequestException:
            raise SplunkError("Splunk search is unavailable.") from None
        if response.status_code < 200 or response.status_code >= 300:
            raise SplunkError(
                f"Splunk search failed (HTTP {response.status_code}).",
                "search_http_error",
            )
        return response

    @staticmethod
    def _iter_results(response):
        for line in response.iter_lines(decode_unicode=True):
            if isinstance(line, bytes):
                line = line.decode("utf-8", errors="replace")
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                raise SplunkError("Splunk returned an invalid search result.") from None
            if isinstance(row, dict) and isinstance(row.get("result"), dict):
                yield row["result"]

    @staticmethod
    def _event_timestamp(value: object) -> datetime:
        if isinstance(value, (int, float)):
            try:
                return datetime.fromtimestamp(value, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                raise SplunkError("Splunk returned an event without a valid timestamp.") from None
        if not isinstance(value, str):
            raise SplunkError("Splunk returned an event without a valid timestamp.")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
            except (ValueError, OverflowError, OSError):
                raise SplunkError("Splunk returned an event without a valid timestamp.") from None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _event_from_result(row: dict[str, Any]) -> LogEvent:
        metadata = row.get("metadata", {})
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except json.JSONDecodeError:
                metadata = {"value": metadata}
        if not isinstance(metadata, dict):
            metadata = {"value": metadata}
        event_source = row.get("source")
        metadata = {**metadata, "event_source": event_source}
        return LogEvent(
            timestamp=SplunkClient._event_timestamp(row.get("_time", row.get("timestamp"))),
            category=str(row.get("category") or "external"),
            event_name=str(row.get("event_name") or "splunk_event"),
            source="splunk",
            severity=str(row.get("severity") or "info"),
            message=str(row.get("message") or ""),
            metadata=metadata,
        )

    def search_events(
        self,
        *,
        start_time: datetime | None,
        end_time: datetime | None,
        category: str | None,
        text: str | None,
        limit: int,
        severity: str | None = None,
    ) -> list[LogEvent]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        bounded_limit = min(limit, 200)
        response = self._run_search(
            f"{self._search_base(category=category, severity=severity, text=text)} "
            f"| head {bounded_limit}",
            start_time=start_time,
            end_time=end_time,
        )
        events = []
        try:
            for row in self._iter_results(response):
                events.append(self._event_from_result(row))
                if len(events) >= bounded_limit:
                    break
        except requests.RequestException:
            raise SplunkError("Splunk search result stream failed.") from None
        return events

    def aggregate_events(
        self,
        *,
        start_time: datetime | None,
        end_time: datetime | None,
        category: str | None,
        severity: str | None,
        text: str | None,
    ) -> dict[str, object]:
        response = self._run_search(
            f"{self._search_base(category=category, severity=severity, text=text)} "
            "| stats count as total_events earliest(_time) as first_timestamp "
            "latest(_time) as last_timestamp by category severity event_name",
            start_time=start_time,
            end_time=end_time,
        )
        by_category: dict[str, int] = {}
        by_severity: dict[str, int] = {}
        by_event_name: dict[str, int] = {}
        total_events = 0
        first_time = None
        last_time = None
        try:
            for row in self._iter_results(response):
                try:
                    count = int(row.get("total_events", 0))
                except (TypeError, ValueError):
                    raise SplunkError("Splunk returned an invalid aggregate result.") from None
                category_key = str(row.get("category") or "external")
                severity_key = str(row.get("severity") or "info")
                event_key = str(row.get("event_name") or "splunk_event")
                total_events += count
                by_category[category_key] = by_category.get(category_key, 0) + count
                by_severity[severity_key] = by_severity.get(severity_key, 0) + count
                by_event_name[event_key] = by_event_name.get(event_key, 0) + count
                row_first = row.get("first_timestamp")
                row_last = row.get("last_timestamp")
                if row_first is not None:
                    parsed_first = self._event_timestamp(row_first)
                    if first_time is None or parsed_first < first_time:
                        first_time = parsed_first
                if row_last is not None:
                    parsed_last = self._event_timestamp(row_last)
                    if last_time is None or parsed_last > last_time:
                        last_time = parsed_last
        except requests.RequestException:
            raise SplunkError("Splunk aggregate result stream failed.") from None
        return {
            "total_events": total_events,
            "by_category": by_category,
            "by_severity": by_severity,
            "by_event_name": by_event_name,
            "first_timestamp": first_time.isoformat() if first_time else None,
            "last_timestamp": last_time.isoformat() if last_time else None,
        }

    def forward_event(self, event: LogEvent) -> None:
        token = self._credential("hec_token")
        payload = {
            "time": self._event_timestamp(event.timestamp.isoformat()).timestamp(),
            "host": "jarvis",
            "source": "jarvis",
            "sourcetype": "jarvis:activity",
            "index": self.config.index,
            "event": {
                "timestamp": event.timestamp.isoformat(),
                "category": event.category,
                "event_name": event.event_name,
                "source": event.source,
                "severity": event.severity,
                "message": event.message,
                "metadata": event.metadata,
            },
        }
        try:
            response = requests.post(
                self.config.hec_url,
                headers={
                    "Authorization": f"Splunk {token}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=_TIMEOUT_SECONDS,
            )
        except requests.RequestException:
            raise SplunkError("Splunk forwarding is unavailable.") from None
        if response.status_code < 200 or response.status_code >= 300:
            raise SplunkError(
                f"Splunk forwarding failed (HTTP {response.status_code}).",
                "forward_http_error",
            )
        if response.text:
            try:
                result = response.json()
            except (AttributeError, ValueError):
                result = None
            if isinstance(result, dict) and result.get("code", 0) != 0:
                raise SplunkError("Splunk rejected the forwarded event.", "forward_rejected")


def process_forward_queue(
    store: LogStore,
    config: SplunkConfig | None,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    if config is None or not config.forwarding_enabled:
        return {"attempted": 0, "forwarded": 0, "retried": 0, **store.get_forwarding_status()}
    now = now or datetime.now(timezone.utc)
    client = SplunkClient(config)
    pending = store.list_pending_forward_events(now=now, limit=_MAX_BATCH)
    forwarded = 0
    retried = 0
    for event, attempts in pending:
        try:
            client.forward_event(event)
            store.mark_forwarded(event.id)
            forwarded += 1
        except SplunkError as exc:
            delay = min(30 * (2 ** attempts), 3600)
            store.mark_forward_retry(
                event.id,
                retry_at=datetime.now(timezone.utc) + timedelta(seconds=delay),
                error_code=exc.code,
            )
            retried += 1
    return {
        "attempted": len(pending),
        "forwarded": forwarded,
        "retried": retried,
        **store.get_forwarding_status(),
    }
