# Voice-First Splunk-Like Log Analysis Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add local-first, voice-driven log search and LLM interpretation to JARVIS, with optional Splunk search and forwarding.

**Architecture:** Record structured app events in a local SQLite store and expose bounded search/aggregation actions through the existing Gemini Live action-discovery flow. When configured, a Splunk adapter searches remote data; forwarding starts only after explicit user opt-in and never makes local logging depend on network availability.

**Tech Stack:** Python, SQLite (`sqlite3`), existing asyncio/Gemini Live action loader, Splunk HEC for event forwarding, Splunk REST search API.

**Spec:** `docs/superpowers/specs/2026-11-26-voice-splunk-logs-design.md`

## Global Constraints

- Do not persist raw microphone audio, full conversation transcripts, full action arguments, or secrets in event logs; keep Splunk credentials in the existing secure settings mechanism, not in event data or model-visible results.
- Sample CPU, RAM, GPU, and CPU temperature every 10 seconds while the existing
  system-monitor task is active. Store the time series locally for analysis;
  do not forward metric samples to Splunk.
- Make local logs usable without Splunk; local SQLite remains the durable source of truth.
- Require an explicit user action before forwarding events to Splunk.
- Search both local and Splunk sources by default when configured, label each source, and return local partial results if Splunk is unavailable.
- Use typed tool arguments and bounded, parameterized searches; never execute model-generated SQL or SPL.
- Use a proposed 30-day local retention default and provide a way to inspect recent logs and clear local data.
- Distinguish recorded facts from LLM interpretation and state the time range and source scope used.

## Review Focus

- Search text containing SQL metacharacters must be treated as data, not executable SQL; pin this in `test_search_text_is_parameterized`.
- Empty and oversized result sets must stay bounded and clearly reported; pin this in `test_search_caps_limit` and `test_empty_search_returns_no_matches`.
- Malformed or out-of-range voice tool arguments must not cause unbounded queries; pin this in `test_search_logs_rejects_invalid_time_range_and_limit`.
- Splunk outages must preserve local results and report the remote failure; pin this in `test_search_returns_local_results_when_splunk_is_unavailable`.
- Sensitive conversation and action inputs must not be persisted or forwarded; pin this in `test_event_capture_omits_transcript_and_raw_tool_arguments`.

---

### Task 1: Create the local structured event store

**Files:**
- Create: `core/log_store.py`
- Create: `tests/__init__.py`
- Test: `tests/test_log_store.py`

**Interfaces:**
- Produces: `LogEvent` dataclass with `timestamp`, `category`, `event_name`, `source`, `severity`, `message`, JSON-serializable `metadata`, and optional trailing `id: int | None = None`.
- Produces: `LogStore(path: Path)` with `add_event(event: LogEvent) -> int`, `search_events(*, start_time: datetime | None, end_time: datetime | None, category: str | None, severity: str | None, text: str | None, limit: int = 200) -> list[LogEvent]`, `clear_events() -> int`, and `prune_before(cutoff: datetime) -> int`.
- Persistence: create the schema on first use; store metadata as JSON; use parameterized SQL for every filter and text search.

- [ ] **Step 1: Write focused failing tests** named `test_event_round_trip_json_metadata`, `test_search_filters_by_category_and_time`, `test_search_text_is_parameterized`, `test_search_caps_limit`, `test_clear_events_removes_local_rows`, `test_prune_before_keeps_newer_events`, and `test_database_file_is_released_after_operation`.
- [ ] **Step 2: Run `python -m unittest tests.test_log_store -v`** and confirm the new tests fail because `LogStore` is not implemented.
- [ ] **Step 3: Implement `LogEvent` and `LogStore` in `core/log_store.py`** using the Python standard-library `sqlite3` module and a bounded maximum result count of 200.
- [ ] **Step 4: Run `python -m unittest tests.test_log_store -v`** and confirm all store tests pass.
- [ ] **Step 5: Commit** as `feat: add local structured log store`.

### Task 2: Capture approved JARVIS event categories

**Files:**
- Create: `core/log_capture.py`
- Modify: `main.py`
- Modify: `actions/background_monitor.py`
- Test: `tests/test_log_capture.py`

**Interfaces:**
- Consumes: `LogEvent` and `LogStore.add_event` from Task 1.
- Produces: `get_default_log_store() -> LogStore`, creating the SQLite file as `MEMORY_PATH.with_name("logs.sqlite3")`; `capture_session_summary(store: LogStore, summary: str, *, session_id: str | None) -> int`, `capture_tool_event(store: LogStore, *, name: str, outcome: str, duration_ms: int) -> int`, `capture_system_status(store: LogStore, metrics: Mapping[str, object]) -> int`, and `capture_monitor_event(store: LogStore, *, topic: str, action: str, outcome: str) -> int` in `core/log_capture.py`.
- Conversation events contain generated session summary and session metadata only. Tool events contain tool name, outcome, and timing, not argument values. System status events are recorded only when status is requested. Background-monitor events contain topic/action/outcome, not secrets.

- [ ] **Step 1: Write failing tests** named `test_default_store_uses_memory_directory`, `test_event_capture_omits_transcript_and_raw_tool_arguments`, `test_system_status_snapshot_is_stored`, and `test_background_monitor_result_is_logged`.
- [ ] **Step 2: Run `python -m unittest tests.test_log_capture -v`** and confirm the event-capture tests fail.
- [ ] **Step 3: Add capture calls at the existing session-summary, tool-result, system-status, and monitor-result boundaries** in the listed files; keep database work off the live voice loop where it may block.
- [ ] **Step 4: Run `python -m unittest tests.test_log_capture -v`** and verify stored events contain only the approved fields.
- [ ] **Step 5: Commit** as `feat: capture assistant activity logs`.

### Task 3: Add bounded voice search and analysis actions

**Files:**
- Create: `core/log_analytics.py`
- Create: `actions/search_logs.py`
- Create: `actions/summarize_logs.py`
- Modify: `core/log_store.py`
- Test: `tests/test_log_analytics.py`

**Interfaces:**
- Consumes: `LogStore.search_events` from Task 1 and the repository's one-`TOOL`-per-module action contract.
- Produces: `LogStore.aggregate_events(*, start_time, end_time, category, severity, text) -> dict[str, object]`; `SearchFilters` plus `parse_filters(parameters: Mapping[str, object], *, default_limit: int) -> tuple[SearchFilters, int]` in `core/log_analytics.py`; action handlers `search_logs(parameters: dict, player=None) -> str` and `summarize_logs(parameters: dict, player=None) -> str` in separate auto-discovered action modules.
- Each action returns JSON-serialized text through the existing function-response protocol. Search results include applied scope and matching evidence; summaries aggregate all matching records, not only the 200-row result window. No-match responses say so explicitly.

- [x] **Step 1: Write failing tests** named `test_search_logs_uses_validated_filters`, `test_search_logs_rejects_invalid_time_range_and_limit`, `test_empty_search_returns_no_matches`, and `test_summary_aggregates_all_matching_events`.
- [x] **Step 2: Run `python -m unittest tests.test_log_analytics -v`** and confirm the actions are unavailable or fail validation.
- [x] **Step 3: Implement shared filter validation and JSON result formatting in `core/log_analytics.py`**, including exact ISO-8601 parsing and category/severity validation; add `aggregate_events` to the store using the same parameterized filters.
- [x] **Step 4: Add one `TOOL` declaration and handler per action module** in `actions/search_logs.py` and `actions/summarize_logs.py`, following the existing handler signature and passing only validated values to `LogStore`.
- [x] **Step 5: Run `python -m unittest tests.test_log_analytics -v`** and verify results are bounded and carry evidence plus scope.
- [x] **Step 6: Commit** as `feat: add voice log search actions`.

### Task 4: Add optional Splunk configuration, search, and forwarding

**Files:**
- Create: `core/splunk_client.py`
- Modify: `core/log_store.py`
- Modify: `memory/config_manager.py`
- Modify: `ui.py`
- Modify: `main.py`
- Modify: `core/log_analytics.py`
- Modify: `actions/search_logs.py`
- Modify: `actions/summarize_logs.py`
- Test: `tests/test_splunk_client.py`

**Interfaces:**
- Produces: `SplunkConfig(base_url: str, hec_url: str, token_secret_ref: str, index: str, forwarding_enabled: bool)`; never return credential material to an action result.
- Produces: `SplunkClient.search_events(*, start_time: datetime, end_time: datetime, category: str | None, text: str | None, limit: int) -> list[LogEvent]` using the supported REST search API and `SplunkClient.forward_event(event: LogEvent) -> None` using HEC.
- Produces: `LogStore.list_pending_forward_events(*, now: datetime, limit: int = 100) -> list[tuple[LogEvent, int]]`, `mark_forwarded(event_id: int) -> None`, and `mark_forward_retry(event_id: int, *, retry_at: datetime, error_code: str) -> None`. The integer is the attempt count. Retry state stays local; stop retrying after 5 attempts and retain the original local event.
- Searches query both local and Splunk sources when configured. On remote failure, return local results with a visible partial-results warning.

- [x] **Step 1: Write failing tests** named `test_config_rejects_invalid_endpoint`, `test_secret_is_not_serialized_or_returned`, `test_hec_payload_uses_structured_event`, `test_rest_search_parses_source_labelled_events`, `test_forwarding_requires_explicit_opt_in`, `test_retry_stops_after_five_attempts`, and `test_search_returns_local_results_when_splunk_is_unavailable`.
- [x] **Step 2: Run `python -m unittest tests.test_splunk_client -v`** and confirm the adapter tests fail before implementation.
- [x] **Step 3: Implement `SplunkClient` and configuration** using mocked HTTP responses in tests; leave live Splunk validation explicitly pending until a server is configured.
- [x] **Step 4: Add the durable forwarding outbox to `core/log_store.py` and run its dispatcher from the application background loop**; queue only events captured after forwarding is enabled, fetch at most 100 per batch, retry each event up to 5 times with backoff, retain all local events after delivery or failure, and do not send queued events while forwarding is disabled.
- [x] **Step 5: Combine source-labelled local and remote results in the log actions** without hiding partial failures; do not backfill older local events to Splunk automatically.
- [x] **Step 6: Run `python -m unittest tests.test_splunk_client tests.test_log_analytics -v`** and verify success, partial failure, and credential redaction cases.
- [x] **Step 7: Commit** as `feat: add optional Splunk connector`.

### Task 5: Expose log inspection, retention, and deletion

**Files:**
- Modify: `actions/search_logs.py`
- Modify: `actions/summarize_logs.py`
- Modify: `ui.py`
- Create: `core/log_ui.py`
- Modify: `core/log_capture.py`
- Modify: `main.py`
- Test: `tests/test_log_ui.py`
- Modify: `readme.md`

**Interfaces:**
- Consumes: the event/search results and source labels from Tasks 1, 3, and 4.
- Produces: a recent-log view in the existing content surface, clear-local-log action, and 30-day default pruning behavior with visible retention information.
- Local log deletion does not change remote Splunk data; explain this distinction before confirmation.

- [x] **Step 1: Write failing tests** named `test_recent_logs_show_scope_and_source`, `test_clear_logs_requires_confirmation_and_only_clears_local_data`, `test_retention_prunes_only_events_older_than_30_days`, `test_recent_log_content_fits_the_content_panel_limit`, `test_log_action_content_keeps_scope_source_and_partial_warning`, `test_search_scope_reports_local_and_configured_splunk_sources`, and `test_summary_scope_reports_local_and_configured_splunk_sources`.
- [x] **Step 2: Run `python -m unittest tests.test_log_ui -v`** and confirm the new log-inspection behavior is not present.
- [x] **Step 3: Display recent query evidence and aggregates through the existing content surface** and add a confirmation-gated local clear action.
- [x] **Step 4: Apply the 30-day default retention policy** without deleting newer events or remote Splunk data; document the behavior and clear controls.
- [x] **Step 5: Run `python -m unittest tests.test_log_ui -v`**, then `python -m unittest discover -s tests -v` for the complete test suite.
- [x] **Step 6: Commit** as `feat: expose log explorer and retention controls`.

### Task 6: Add on-device system history and voice trend analysis

**Files:**
- Modify: `actions/system_monitor.py`
- Modify: `core/log_store.py`
- Modify: `core/log_capture.py`
- Create: `core/system_analytics.py`
- Create: `actions/analyze_system_metrics.py`
- Modify: `main.py`
- Modify: `core/log_ui.py`
- Modify: `ui.py`
- Test: `tests/test_system_monitoring.py`
- Modify: `tests/test_log_ui.py`
- Modify: `readme.md`

**Interfaces:**
- Consumes: the existing 10-second CPU/RAM/GPU/temperature checks and local SQLite store.
- Produces: a dedicated local metric-history table, a voice action that reports
  bounded trend analysis and cautious threshold-crossing estimates, and cleanup
  of metric history through the existing retention and clear-local controls.
- Forecasts require at least 12 readings spanning at least one minute, a
  sufficiently consistent rising trend, and a crossing within the next hour.
  They are estimates, not guarantees. Resource metrics are not forwarded to
  Splunk; existing opt-in forwarding remains for activity events.

- [x] **Step 1: Add failing tests** for persisted metric history, retention,
  voice analysis, sparse-history handling, bounded forecasts, and clear-local behavior.
- [x] **Step 2: Run the focused tests** and verify they fail because the requested
  metric-history and analysis behavior is missing.
- [x] **Step 3: Store bounded metric samples locally** and reuse the existing
  monitor check so sampling does not add a second CPU/GPU probe.
- [x] **Step 4: Add the validated voice analysis action** and display its scope,
  evidence, forecast horizon, and limitations in the content panel.
- [x] **Step 5: Include metric samples in the existing 30-day retention and
  confirmation-gated local deletion behavior.**
- [x] **Step 6: Run focused and full test suites, then review the final diff.**
