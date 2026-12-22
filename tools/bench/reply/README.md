# Reply latency comparison

Compare configurations of a short Hungarian turn, stage by stage, on the frozen [corpus](../../../contracts/metrics/README.md). Offline by default, in virtual time and reproducible from a seed.

```sh
python -m tools.bench.reply --markdown
python -m tools.bench.reply --seed 2 --repeats 20 --only pooled-tts > result.json
```

**Every provider duration in an offline run is an input from [candidates.json](candidates.json).** The defaults follow the example budget of the legacy assessment, and the numbers for the two model aliases are assumptions. An offline run shows what a switch does to the turn and whether it breaks one. It does not measure or rank a model. PR-019 selects on acoustic targets.

## What runs

Real: `Endpointer` and its Hungarian rules, `Session`, its writer, `Trace`, and `Gateway` with its request builder, stream decoder, quota and deadline. Doubles: speech and VAD windows, recognizer, HTTP pool, segmenter, synthesizer, first packet and socket. [parts.py](parts.py) holds the doubles and all glue to SV-015 and SV-016, [speech.py](speech.py) the upload.

## Switches

The first candidate is `reference` and the baseline. Change one switch per candidate. `changed` in the output names the switches that differ.

| Switch | Owner |
|---|---|
| `model` | `Config.model` of the gateway. Offline the name also selects the injected delays. |
| `quick_ms`, 350–750 | `Policy` of SV-013. Other holds protect hesitations and are refused. |
| `first_min`, `first_force` | Length of the first segment. They act on the stand-in until SV-015 accepts thresholds. |
| `pooled` | Without pooling each synthesis request pays `connect`. |
| `fast_phrases` | Requests answered without a model. |

A delay is `[base, jitter]` in microseconds, uniform. Every candidate meets the same draws for the same seed, fixture and repeat.

## Output

`reports` has one PR-002 report per path: `ordinary`, `tool` and `fast_path`. A request that the fast path missed counts as `ordinary`. [tools/compare](../../compare/README.md) defines the rows, denominators and deltas. Deltas need 20 repeats and exist per fixture. Pooled rows of two candidates with different `fast_phrases` cover different requests.

`bench_spans` holds what `metrics-v1.0` has no name for:

| Span | Meaning |
|---|---|
| `vad_end_to_partial` | End of the last voiced VAD window until recognizer text covers it. Injected as `partial`. Missing if the final result came first. |
| `last_text_to_stream_end` | Last model text until the validated `[DONE]`. A `[DONE]` split across chunks is injected as `done`. It delays every tool proposal and the only segment of a one-sentence reply. |
| `dispatch_to_tool_proposal` | Model stage of a tool turn. |
| `last_voice_to_socket_write` | The whole server-side turn. Not audible latency. |

`quality` counts failures, split turns, wrong answers and hesitations. Split turns are failures. `qualified` is 1 if all planned attempts ran without any of them. A wrong answer has the wrong action or lacks a stem that the label in [requests.json](requests.json) requires. Style and facts need a listener. `usage` gives gateway units (offline an estimate at four bytes per token) and synthesis characters.

Exit codes: 0 complete, 2 refused input, 3 incomplete because the spend cap was reached.

## Live model, owner only

Without flags the process blocks all external network access before the first turn. A live model needs `--owner-approved-live` **and** `--spend-cap-units N` together, plus `MIKROBI_BENCH_GATEWAY_URL` and `MIKROBI_BENCH_GATEWAY_KEY`. Anything less is refused. Units are gateway tokens. The cap covers all candidates of one process. An attempt starts only if its worst case of 8,192 units still fits, and an uncertain attempt costs all of them. Set `model` to the real gateway name in a copy of `candidates.json`.

Only the model is live. Its text goes to the doubles, proposals are compared and dropped, and only the synthetic requests, their context and the standard persona are sent. This path has never run against a provider.
