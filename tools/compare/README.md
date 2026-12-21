# Offline trace comparison

Run from the repository root in the locked environment. The tool uses the [PR-001 registry](../../contracts/metrics/README.md) and its executable validator and scorer in `tests/pr_001/validator.py`. Use synthetic inputs only. No media or individual correlation IDs go into the report.

```sh
python -m tools.compare onset - < reference-and-answer.wav
python -m tools.compare report device.json --server server.json --acoustic recorder.json
python -m tools.compare report device.json --server server.json --baseline baseline.json --markdown
python -m tools.compare report device.json --legacy --server server.json --interval opus_to_socket_write
```

## Input

Each trace file contains a JSON array of PR-001 records. Split the synthetic `examples/wake.json` record by clock for a minimal device and server pair. Keep exactly one clock under `markers` per record. Put the object from `onset` under `markers.recorder` on a recorder record. Its media correlation fields refer to the shared packet, independently of the recorder sample rate.

The device file enumerates every attempt, including cancellations and failures. Give each source one observation per attempt. Match run and attempt, session, turn, stream, sequence, the full sample range, environment, cohort, origin and reply class. Both attempt and turn must be unique within each source. A duplicated device attempt counts once with no observations. Conflicting attempt classifications invalidate the input. Failure outcomes take precedence over other outcomes, then the first non-ok outcome wins in device, server, recorder order.

Use `--legacy` only for a single client. The key becomes run and explicit ordinal. Shared media fields must still agree. Unpaired counts cover both missing and rejected matches. Ambiguous and mismatched counts describe rejected device attempts within those totals. An unmatched run or attempt has no peer candidate.

## Scoring

By default, score applicable intervals declared by both endpoint names in a block. If the entire clock is unpaired, use the input declarations to show unavailable spans. Repeat `--interval NAME` to specify required spans even without a source. A present source must provide both endpoints for scored intervals, using explicit null for unobserved values. Missing clocks contribute null endpoints. All differences use a single clock and acquisition.

JSON groups blocks by cohort/origin/reply class. Environment enums use zero-based registry indices. Aliases retain their numeric values. The disjoint counts satisfy `attempts = valid + missing + failed`. Failed covers all PR-001 failure outcomes. Valid and missing partition the remaining attempts. The statistics use `observed`, including completed spans from failed attempts. PR-001's total missing observations equal `attempts - observed`. The outcome histogram includes cancellations and empty replies.

Supply a previous JSON report to calculate candidate minus baseline in microseconds. Require a unique match on revisions of the registry and corpus, group, block, fixture multiset and fixed environment except firmware revision, server revision, slot role and build profile. Unavailable deltas are null. Use `--markdown` for compact interval and join tables. Input errors exit with code 2 and a numeric diagnostic.

## Controlled acoustic estimate

Use one mono signed 16-bit PCM WAV at a registry recorder rate, with at least 10% quiet background. Pass a path or `-` for standard input. Record one continuous reference and a separated answer, without cues, filler or unrelated sounds. This energy detector cannot distinguish speakers. Check placement and event boundaries independently before using estimates on a bench.

Use 5 ms windows. RMS must reach both 512 S16 units and three times the tenth-percentile background estimate. Require 15 ms sustained energy and bridge gaps shorter than 40 ms. The first burst ends the reference, the next starts the answer and the last ends the speaker tail. Require 15 ms of trailing quiet to confirm an end. Use the first or last sample of the detected window, truncated to whole microseconds from origin 1. Unresolved offsets remain null.
