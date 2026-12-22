# Reply latency comparison

Compare configurations of a short Hungarian turn, stage by stage, on the frozen [corpus](../../../contracts/metrics/README.md). Offline by default, in virtual time and reproducible from a seed.

```sh
python -m tools.bench.reply --markdown
python -m tools.bench.reply --seed 2 --repeats 20 --only pooled-tts > result.json
```

**Every provider duration in an offline run is an input from [candidates.json](candidates.json).** The defaults follow the example budget of the legacy assessment, and the numbers for the two model aliases are assumptions. An offline run shows what a switch does to the turn and whether it breaks one. It does not measure or rank a model. PR-019 selects on acoustic targets.

## What runs

Real: `Endpointer` and its Hungarian rules, `Segmenter`, `Session`, its writer, `Trace`, and `Gateway` with its request builder, stream decoder, quota and deadline. Doubles: speech and VAD windows, recognizer, HTTP pool, synthesizer, first packet and socket. [parts.py](parts.py) holds the doubles, [speech.py](speech.py) the upload.

## Switches

The first candidate is `reference` and the baseline. Change one switch per candidate. `changed` in the output names the switches that differ.

| Switch | Owner |
|---|---|
| `model` | `Config.model` of the gateway. Offline the name also selects the injected delays. |
| `quick_ms`, 350–750 | `Policy` of SV-013. It moves only the commands listed there. The corpus has none, so `quick_commands` is 0 and `quick-350` and `quick-750` equal the reference. Leave them out of a live run with `--only`. Other holds protect hesitations and are refused. |
| `first_min`, `first_force` | Length of the first segment in SV-015's `Segmenter`. `first_min` is below `first_force`. |
| `pooled` | Without pooling each synthesis request pays `connect`. |
| `fast_phrases` | Requests answered without a model. |

A delay is `[base, jitter]` in microseconds, uniform. Every candidate meets the same draws for the same seed, fixture and repeat.

## Output

The result starts with the inputs of the run and says which delays were injected and whether `model_units` is an estimate. `sources` labels every row of a report `injected`, `measured` or `mixed`. `--markdown` prints both.

`reports` has one PR-002 report per path: `ordinary`, `tool`, `fast_path` and, live only, `cold`. A request that the fast path missed counts as `ordinary`. Tool turns declare model text too, because a model may add some. A plain proposal has none and counts as missing in `dispatch_to_model_text`. If PR-002 refuses a report, `rejected` holds the reason and the records of all its turns. [tools/compare](../../compare/README.md) defines the rows, denominators and deltas. Deltas need 20 repeats and exist per fixture. Pooled rows of two candidates with different `fast_phrases` cover different requests.

`bench_spans` holds what `metrics-v1.0` has no name for:

| Span | Meaning |
|---|---|
| `vad_end_to_partial` | End of the last voiced VAD window until recognizer text covers it. Injected as `partial`. Missing if the final result came first. |
| `last_text_to_stream_end` | Last model text until the validated `[DONE]`. A `[DONE]` split across chunks is injected as `done`. It delays every tool proposal and the only segment of a one-sentence reply. |
| `dispatch_to_tool_proposal` | Model stage of a tool turn. |
| `last_voice_to_socket_write` | The whole server-side turn. Not audible latency. |

`quality` counts failures, split turns, wrong answers and hesitations. Split turns are failures. `without_usage` marks the candidate whose attempt ended a live run. `qualified` is 1 if all planned attempts ran without any of these. A wrong answer has the wrong action or lacks a stem that the label in [requests.json](requests.json) requires. Style and facts need a listener. `usage` gives gateway units (offline an estimate at four bytes per token) and synthesis characters.

Candidates take turns after every repeat, in rotating order. An interrupted run prints what it has.

Exit codes: 0 complete, 2 refused input, 3 incomplete because the spend cap was reached, 4 ended at an attempt without accepted usage (live only), 5 a report was refused and its records are under `rejected`.

## Live model, owner only

Without flags the process blocks all external network access before the first turn. A live model needs `--owner-approved-live` **and** `--spend-cap-units N` together, plus `MIKROBI_BENCH_GATEWAY_URL` and `MIKROBI_BENCH_GATEWAY_KEY`. Anything less is refused. In a copy of `candidates.json`, rename the entry under `models` to the real gateway name and set `model` to the same name. The delays of that entry stay required and have no effect live.

**The cap counts booked units, summed over all candidates of the process.** Units are the tokens that the gateway reports, plus one per session. An attempt starts only if 8,192 units still fit. If its usage report is missing, invalid or not below 8,192, or if the request fails, the whole run ends with exit code 4 and sends nothing more. **The remaining worst case is that one attempt.** Its real cost is unknown and can exceed the 8,192 units booked for it, and so the cap. Check the gateway's own accounting after exit code 4. The cap is not a money value and does not replace a limit at the provider.

The first model turn of each session opens a connection, so it is reported under `cold`. That is the same fixture once per repeat, plus the first one after a failed turn. A connection that is lost between two turns is not detected.

Only the model is live. Its text goes to the doubles, proposals are compared and dropped, and only the synthetic requests, their context and the standard persona are sent. This path has never run against a provider.
