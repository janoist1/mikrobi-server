# Offline trace comparison

Run from the repository root in the locked environment. The tool uses the [PR-001 registry](../../contracts/metrics/README.md) and [executable contract](../metrics/contract.py). Its `load_registry` resolves the matching `intervals.v1.json`. Use synthetic inputs only. No media or individual correlation IDs go into the report.

```sh
python -m tools.compare onset --reference-us 140000 - < reference-and-answer.wav
python -m tools.compare report device.json --server server.json --acoustic recorder.json
python -m tools.compare report device.json --server server.json --baseline baseline.json --markdown
python -m tools.compare report device.json --legacy --server server.json --interval opus_to_socket_write
```

## Input

Each trace file contains a JSON array of PR-001 records. Split the synthetic `examples/wake.json` record by clock for a minimal device and server pair. Keep exactly one clock under `markers` per record. Put the object from `onset` under `markers.recorder` on a recorder record. Its media correlation fields refer to the shared packet, independently of the recorder sample rate.

The device file enumerates every attempt, including cancellations and failures. Give each source one observation per attempt. Match run and attempt, session, turn, stream, sequence, the full sample range, environment, cohort, origin and both planned and observed reply classes. Both attempt and turn must be unique within each source. A duplicated device attempt counts once with no observations. Conflicting attempt classifications invalidate the input. Failure outcomes take precedence over other outcomes, then the first non-ok outcome wins in device, server, recorder order.

Use `--legacy` only for a single client. The key becomes run and explicit ordinal. Shared media fields must still agree. Unpaired counts cover both missing and rejected matches. Ambiguous and mismatched counts describe rejected device attempts within those totals. An unmatched run or attempt has no peer candidate.

## Scoring

By default, score applicable intervals whose endpoint names appear anywhere in the input, including rejected records. Only paired sources can supply their offsets. Missing clocks and sources declaring neither endpoint contribute unavailable spans. If either endpoint is declared, supply both, using explicit nulls for unavailable values. Repeat `--interval NAME` to require both keys on each applicable, present source. All differences use a single clock and acquisition.

JSON and Markdown mark the scope of every interval row. Environment enums use zero-based registry indices. Aliases retain their numeric values.

- **Fixture rows** use `scope = 1` under `blocks`. Group by cohort, origin and planned reply class, falling back to observed class when no plan exists. The numeric `planned` flag distinguishes these cases. Partition by fixture and wake phrase for baseline deltas.
- **Block rows** use `scope = 2` under `pooled`. For each cohort, origin and block, score all eligible individual attempts together across fixtures. Intervals that require wake phrase grouping get one row per phrase. Each attempt contributes once per scope. Use only one scope when adding counts.

For pooled rows, `gate_pass` is 1 only with complete evidence and passing absolute limits. A breach or failure with sufficient evidence gives 0. Incomplete evidence leaves the verdict null. Fixture rows and intervals without hard limits have no verdict. The [scorecard](../../docs/SCORECARD.md) still requires two matched warm blocks and independent speech quality evidence before release.

- For intervals requiring a plan, `unplanned_attempts` counts all turns without `planned_reply_class` in the same cohort, origin and block, before filtering by reply. `unplanned_exclusions` counts the subset outside the interval statistics. Even one missing plan keeps the verdict open. For example, 20 confirmed but unplanned answers and five unclassified failures yield 20 timing observations, 25 unplanned attempts, five exclusions and a null verdict.
- `unjoined_records` counts server and recorder records that paired with no attempt. `unjoined_attempts` counts attempts that at least one supplied file does not cover, each once. A named file without records is an error, not an omitted source. Both span the whole report, because a rejected record can hold a failure of any block. Either one keeps every verdict open. The warm answer gate also needs a server file, and `absent_server` is 1 without one.
- The warm answer gate requires an OK outcome and explicit zero `clipped_prefixes` on the device and each matched server and recorder record. `unknown_clipping` counts scored attempts with any missing or null counter. `clipped_attempts` counts attempts with any positive reading. Each count includes a turn at most once, even if several sources report it. Rejected peers supply no evidence.
- Check `attempts` against `minimum_attempts`, `missing` for unavailable spans and `unresolved_limits` for rules without an absolute threshold, including M0-relative requirements. None can establish a pass with incomplete inputs.

The disjoint counts satisfy `attempts = valid_not_failed + missing + failed`. Failed covers all PR-001 failure outcomes. The statistics use `observed`, including completed eligible spans from failed attempts. PR-001's total missing observations equal `attempts - observed`. The outcome histogram includes cancellations and empty replies.

Supply a JSON report from this version to calculate candidate minus baseline in microseconds. Require a unique match on registry and corpus revision, group, block, fixture, wake phrase, board and environment. Firmware, server and model manifest revisions, provider class, slot role and build profile may differ. Apply the [measurement minimums](../../docs/MIGRATION.md#measurement-contract) per fixture on each side for deltas and per pooled block or wake phrase for gate decisions. Require 20 attempts for voice and 10 for boot and abort. Counts may differ. Unavailable deltas are null.

`baseline_candidates` counts all baseline groups examined. `mismatched_fields` counts differing fields on the closest group, zero if none were supplied. `matching_baselines` counts exact matches before checking the attempt minimum. `baseline_attempts` is zero without a unique matching interval. Use `--markdown` for interval and join tables.

## Diagnostics

A skipped requested interval appears under `skipped` or in a Markdown table. Reason 1 means inapplicable to this group, 2 means no device attempts, which only library callers can reach because the CLI rejects an empty file. The command prints the partial report and exits 3.

Input errors exit 2 with numeric JSON on stderr. `error` codes are 1 for arguments, 2 for file, JSON or report errors, 3 for input records, 4 for interval readings and 5 for acoustic input. `source` is 1 for device, 2 for server or 3 for recorder. `index` counts records from 1 in the original array. Zero indicates no specific source or record. Fixed environment settings must agree across fixtures in the same cohort, origin and block. A conflict identifies the first inconsistent device record in input order.

## Controlled acoustic estimate

Use one mono signed 16-bit PCM WAV at a registry recorder rate, with at least 10% quiet background. Pass a path or `-` for standard input. Set `--reference-us` to the known source stimulus duration in microseconds from first acoustic onset, excluding leading silence and including internal pauses. Use a single reference and leave **at least 40 ms of quiet** between the reference ending and the first answer sound. With less separation the detector can merge a short initial sound into the reference and report a later sound as the onset. The detector cannot identify speakers. Knocks, clustered clicks, cues and filler can create false bursts or shift the first onset. Exclude these from the acquisition and independently check event boundaries before bench use.

Subtract the mean in each 5 ms window. RMS must reach both 512 S16 units and three times the quiet decile RMS. Require 15 ms sustained energy and bridge gaps shorter than 40 ms. Refine both edges using 1 ms windows with the same DC removal and threshold. The first detected onset plus stimulus duration sets the boundary. The last burst before it ends the reference, the first burst at or after it starts the answer and the final burst ends the speaker tail. Allow a burst that began before the boundary to end up to one analysis window (5 ms) beyond it for rounding and short room decay. Keep the measured end and the original answer boundary. A longer overlap or incomplete reference yields all nulls. Calibration charges the full 5 ms allowance plus the absolute error against the 10 ms budget for the injected 100 ms delay. Require 15 ms trailing quiet to confirm an end. Report first or last sample offsets in whole microseconds from origin 1. Unresolved offsets remain null.
