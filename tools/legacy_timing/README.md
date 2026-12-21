# Replay one filtered legacy run

From the repository root run `python -m tools.legacy_timing tests/sv_001/fixtures/encoded_only.json`. Standard output is a JSON array of [metrics-v1.0 records](../../contracts/metrics/README.md). Measures and aliases are integers or null. Strings are restricted to registered classifications and field names. Invalid input exits with status 1 and no output. Wrong argument count exits with status 2.

Supply a nonempty array in increasing ordinal order for one client and run. Use the required PR-001 metadata and environment for each attempt. Optional scalar aliases and sequence are accepted. Replace output markers and counters with an `observations` array, empty if none survived filtering. Each attempt owns one selected reply stream and phase context. Never reuse an attempt alias within the run.

```json
[
  {"attempt": 4, "event": "opus_first", "elapsed_us": 2500000},
  {"attempt": 4, "event": "server_socket_write", "elapsed_us": 2510000},
  {"attempt": 4, "event": "server_queue_sampled", "elapsed_us": 2510000,
   "counters": {"server_queue_age_us": 300}}
]
```

The example above is the observations array only. **PR-003 owns attempt attribution.** Legacy `speech_end`, `eot` and `asr_final` have no `sid`. Bind each to its original attempt at capture, before callbacks can cross a turn boundary. Leave ambiguous marks out and count unpaired attempts separately. The importer can discard correctly tagged late callbacks but cannot detect a stale callback labelled with the new attempt.

Supply whole microseconds from one attempt-local monotonic origin in observation order. The importer adds one for PR-001 offsets. A backward clock step leaves that reading and the remaining suffix unavailable. Begin a fresh run on clock reset. The discarded `speech_end` estimate never participates in clock checks. Legacy `eot` can arrive with the final ASR callback after a later loop sample. Its own reading sets the endpoint without moving the observation clock backwards.

### Applicability and repeated observations

- Add `"inapplicable": ["abort"]` to an attempt with no cancellation. This omits all abort, provider cancellation and worker reclamation marks. For an abort, list individual cancellation groups that do not apply, for example `["tool", "model"]`. The available provider groups are `asr`, `model`, `tts` and `tool`. They affect cancellation markers only. Undeclared groups remain applicable and missing readings stay null. Duplicate, unknown or contradicted exclusions reject the batch.
- Only `server_first_*` stages retain the first reading. The last legacy `eot` before ASR final wins. Repeated committed endpoints, final results, writes, terminal events and queue or resource samples reject the batch.
- Ordinary turns retain the maximum `event_loop_lag_us` and its sample time, keeping the earliest tie. For matched load, PR-001 requires each delay. Supply one separately identified health probe per sample with its own attempt and ordinal. The importer rejects repeated loop readings in `mixed_load`, `isolated_load` or a mixed environment. Use the individual probes for percentiles.
- If measured stages reverse a registered interval, both endpoints become null. All attempts and outcomes survive. The CLI writes the run's reversed-pair count as a single integer to stderr when positive. Python callers can use `import_run(data)` for records and count. Unknown owners, duplicate JSON keys and unregistered fields reject the batch without partial output.
- A cancel dispatch aggregate is kept only when every applicable provider dispatch is observed and the latest one equals it. Aggregate-only legacy evidence is exported as `null`.

Use the original stage names from `d1aba69b` or registered server events. Only attach counters listed on that event. A legacy `speech_end` estimate cannot establish the sample-derived last voice position. This format has no sample anchor, so that marker stays null. A `filler` observation cannot establish an answer. Neither `opus_first` nor a summary duration proves a successful write. Only supply `server_socket_write` for a measured ordinary reply write return. Leave missing observations out of the input. Never supply raw logs, content, identifiers, configuration or wall-clock timestamps.
