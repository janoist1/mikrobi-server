# Mikrobi v1 contract files

[`lifecycle.md`](lifecycle.md) holds the numbered rules, [`telemetry.json`](telemetry.json) the closed telemetry keys (ENV-6), `vectors/` executable examples and [`manifest.json`](manifest.json) pins them all. [PROTOCOL](../../docs/PROTOCOL.md) explains the messages. Python and C++ consumers read these files without changes. All identities, tokens and payloads are synthetic.

## Vector format

Each file has `theme`, `kind` and `vectors`. Every vector has `id`, `topic`, `description`, `direction`, `rules`, `preconditions`, `input` and `expected`. `rules` lists what decides the outcome. An input breaks one rule at most, apart from vectors that test the check order of MED-2.

**`kind: "messages"`.** The receiver in `direction` (`D->S` or `S->D`) is the implementation under test. `input` is a list of steps and `expected` has one entry per step.

- A step has `from` (`D` or `S`) and either `text`, one text message exactly as sent, or `hex`, the bytes of a message. `hex` is a binary message unless the step says `"frame": "text"`, used for invalid UTF-8.
- A step from the side under test replays its own local decision. Its expected result is `sent`: it must emit this message. While the socket is blocked the result is `queued`: the message waits and is not committed.
- A step `{"event": "reconnect"}` admits the same scope on a new socket at the same time, before S noticed the loss of the old one. Its expected `close` concerns the old socket (ADM-5), and the result is `accept` if that had already ended.
- `{"event": "block"}` makes the socket of the side under test take nothing until `{"event": "unblock"}`. The result is `committed` with the exact `messages` that the socket then takes, in order and without the envelope members `v` and `sid`. A media packet appears with its decoded header fields and the payload in hex. A `cancelled` that is due while blocked waits too, so `replies` is empty. The deadline of FEN-8 does not pass in between.
- S under test names its sessions `s1`, `s2` and so on, and skips one that the hello offers to resume.
- `preconditions.session` is `open` or `negotiating`. `negotiated` holds the selected profile of an open session, whose `sid` is `s1`. `server` or `offer` holds the local data for a handshake, `scope` what admission resolved and `records` the stored sessions by `sid`. `state` holds the opened high-water marks, the active turn and its live stream. Without `state` the session has opened nothing. `stream` gives the `packets` and the exclusive sample end `samples` that the live stream has committed or accepted so far.
- Vectors of topic `wrap` are isolated arithmetic probes and not reachable sessions. Before the input, a test-only setter or constructor writes `state.stream.packets` and `state.stream.samples` into the packet and sample counters of the live stream, as uint32 and without any other effect. The two values need not fit each other, so the implementation must not check them against the lifecycle rules. The setter is not part of a product build, and no wire message can do the same.

| Result | Meaning and extra members |
|---|---|
| `accept` | Processed. `media` holds decoded fields: `samples` is the frame size and `end` the exclusive end of the frame before trimming. `packets`, `valid_samples` and `trimmed_samples` report the end that the receiver adopted, after a crossed close too. `selected` holds negotiated values and `restored_turns` the turns whose context S restores. `replies` holds messages that must follow at once. |
| `discard` | Counted and ignored. No message and no other effect may follow. |
| `cancel_turn` | The turn is fenced and `cancel` with `reason` goes out. The session stays open. |
| `sent`, `queued`, `committed` | See the steps of the side under test above. |
| `close` | Fatal error `code`, then WebSocket close `close`. |

**`kind: "admission"`.** `input` is an HTTP request or a revocation, `expected` an HTTP status or a close. A revocation applies to the session that the request before it opened. `preconditions` lists what the listener knows. Header names are lower case.

## Synthetic Opus payloads

Payloads carry a valid TOC byte (RFC 6716, section 3.1) and a few filler bytes. They pass packet inspection and have no meaningful audio, so do not compare decoder output. The TOC byte is `config << 3 | stereo << 2 | code`.

| TOC | config | Meaning | Duration |
|---|---:|---|---|
| `48` | 9 | SILK wideband 20 ms, one frame | 20 ms |
| `50`, `58` | 10, 11 | SILK wideband 40 and 60 ms, one frame | 40, 60 ms |
| `40` | 8 | SILK wideband 10 ms, one frame | 10 ms, never negotiable |
| `d8` | 27 | CELT super-wideband 20 ms, one frame | 20 ms |
| `d9` | 27 | Same with code 1, two equal frames | 40 ms |
| `db 03` | 27 | Same with code 3, count byte 3: three equal frames | 60 ms |
| `4c`, `dc` | 9, 27 | As `48` and `d8` with the stereo bit | rejected |

## Digest

The manifest lists the SHA-256 of `lifecycle.md`, `telemetry.json` and each vector file. Its `digest` is the SHA-256 of that list in `shasum` format, sorted by path:

```sh
cd contracts/v1 && LC_ALL=C shasum -a 256 lifecycle.md telemetry.json vectors/*.json | shasum -a 256
```

A change to any listed file needs a new `vector_revision`, and a changed rule or outcome a new `contract_revision`.
