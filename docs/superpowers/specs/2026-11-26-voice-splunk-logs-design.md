# Voice-First Splunk-Like Log Analysis Design

## Intent

Make JARVIS's existing voice-first assistant useful for understanding operational
logs: users can ask natural-language questions about conversations, tool
executions, system status, and background monitoring, then hear an LLM's
plain-language interpretation and see supporting results. The user chose a
hybrid direction: logs should work inside the app, with optional connection to
Splunk when a server becomes available.

## Goals

- Collect structured, searchable events from the app's existing capabilities.
- Keep a local time series of CPU, memory, GPU, and CPU-temperature samples
  while JARVIS's monitor is running, and expose bounded trend analysis by voice.
- Let users search, summarize, compare, and interpret those events through
  natural voice conversation.
- Keep evidence visible in the existing UI alongside spoken explanations.
- Provide an optional Splunk connection path for sending app events and
  searching data already indexed by a Splunk deployment.
- Keep logging local and useful when no Splunk server is configured.

## Non-goals

- Deploying or managing a Splunk server.
- Setting up syslog, Universal Forwarders, or collectors for firewalls, IDS/IPS,
  Linux hosts, or web servers. Those sources are out of scope unless already
  indexed in the user's Splunk deployment.
- Persisting raw microphone audio or full conversation transcripts.
- Giving the LLM unrestricted SQL or SPL execution, or allowing it to change
  Splunk configuration.
- Building a full SIEM alerting and incident-response product.

## User decisions

- The target is an in-app Splunk-like experience with optional real Splunk
  support (hybrid).
- There is no Splunk instance available during initial implementation.
- Conversation retention is limited to summaries and metadata; raw audio and
  full transcripts are not retained.
- The log domains are voice conversations, tool execution, system status, and
  background monitoring. Resource telemetry is stored separately and remains
  on-device.
- When a Splunk instance is configured, default searches query both local and
  Splunk data and label results by source.

## Approaches

1. **App-local only:** store and analyze app events locally. This is the
   simplest and can be verified without external infrastructure, but does not
   support Splunk deployments.
2. **Splunk-only:** rely on an existing Splunk deployment. This gives access to
   its search and indexing capabilities, but the app would be unusable for log
   analysis until a server is configured.
3. **Local-first hybrid (chosen):** provide a local event store and voice
   analysis by default, plus an optional Splunk connector. This matches the
   user's selected direction and works before a Splunk server exists. The
   connector can be unit-tested, but live compatibility cannot be verified
   until a deployment is available.

## Design

- Use the existing action discovery and Gemini Live voice-tool flow to expose
  log search and analysis actions. Keep the primary interaction conversational;
  show query criteria, matching events, and concise aggregates in the existing
  content surface so spoken interpretations remain auditable.
- Store normalized local events in a local SQLite database. Include event time,
  category/source, severity or outcome where applicable, and structured
  metadata. Do not store full action arguments, secrets, audio, or full
  transcripts.
- Capture conversation summaries and session metadata, tool names/outcomes,
  requested system-status snapshots, background-monitor changes/results, and
  CPU/RAM/GPU/temperature samples every 10 seconds while the existing
  system-monitor task is active.
- Keep time-series samples in a dedicated local SQLite table, apply the existing
  30-day retention policy, and do not forward them to Splunk. Existing explicit
  Splunk forwarding continues to apply to activity events only.
- Compute metric aggregates and forecasts locally. A voice analysis request
  sends only the bounded aggregate result through the existing Gemini Live
  conversation flow; raw time-series samples remain local.
- Expose a voice action for bounded local metric history, averages, peaks,
  trends, current threshold breaches, and conservative threshold-crossing
  estimates. Forecast only with at least 12 samples spanning at least one
  minute, require a consistent rising trend, limit estimates to the next hour,
  and label them as uncertain rather than guaranteed.
- Implement bounded, parameterized searches and aggregates (time range,
  category, severity/outcome, and text terms). The model selects these through
  typed tool arguments; it does not construct executable SQL. Present source
  events or aggregates with the answer, label local and Splunk results
  separately, report partial results if one source is unavailable, and state
  clearly when there are no matching records.
- Add an optional Splunk adapter for authenticated search of existing indexed
  events and forwarding of local structured events. Searches include both
  sources by default when configured. Require an explicit user action to enable
  event forwarding; keep credentials out of prompts and logs. Do not claim live
  integration success without a reachable Splunk instance.
- Keep the local database as the durable source of truth. Use a bounded retry
  queue for forwarding failures, report pending/failed delivery, and never
  block local logging or searches on Splunk availability.
- Provide a way to inspect recent logs and clear local log data. Use a proposed
  30-day local retention default, with the retention behavior and setting
  confirmed during implementation if an existing project convention applies.

## Constraints and risks

- The app currently has no Splunk server to validate against; network behavior,
  authentication, and SPL compatibility require a later live integration test.
- The monitor samples only resource metrics already available to JARVIS; it
  does not ingest arbitrary operating-system event logs or process command lines.
- Summaries and metadata still contain potentially sensitive information.
  Keep the event schema minimal, avoid logging secrets or raw tool inputs, and
  make local deletion discoverable.
- Log analysis must be evidence-based: distinguish recorded facts from LLM
  interpretation and include the time range and scope used for each answer.
- Any retention policy must not silently delete data without communicating the
  configured behavior.

## Left to the builder

- Follow the repository's existing persistence, settings, and UI conventions
  where they differ from the proposed SQLite/content-surface approach.
- Select the supported Splunk API endpoints and authentication mechanism, and
  document the exact configuration fields without exposing credentials.
- Add focused tests for local event capture, bounded search, tool argument
  validation, and connector failure reporting.
- Make the log view and voice actions handle empty, large, and malformed
  result sets without hiding errors.
