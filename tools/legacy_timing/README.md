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

The example above is the observations array only. Tag each callback with its original attempt. Supply whole microseconds from one attempt-local monotonic origin, in observation order. The importer adds one for PR-001 offsets. It validates late callbacks before discarding them. The first reading wins. A backward clock step leaves that reading and the remaining suffix unavailable. Begin a fresh run on clock reset. Reversed semantic intervals, unknown owners, duplicate keys and unregistered fields reject the batch.

Use the original stage names from `d1aba69b` or registered server events. Only attach counters listed on that event. A legacy `speech_end` estimate cannot establish the sample-derived last voice position. This format has no sample anchor, so that marker stays null. A `filler` observation cannot establish an answer. Neither `opus_first` nor a summary duration proves a successful write. Only supply `server_socket_write` for a measured ordinary reply write return. Leave missing observations out of the input. Never supply raw logs, content, identifiers, configuration or wall-clock timestamps.
