# Mikrobi v1 contract files

[`lifecycle.md`](lifecycle.md) holds the numbered rules, `vectors/` holds executable examples of them and [`manifest.json`](manifest.json) pins both. [PROTOCOL](../../docs/PROTOCOL.md) explains the messages. Python and C++ consumers read these files without changes. All identities, tokens and payloads are synthetic.

## Vector format

Each file has `theme`, `kind` and `vectors`. Every vector has `id`, `topic`, `description`, `direction`, `rules`, `preconditions`, `input` and `expected`. `rules` lists what decides the outcome. An input breaks one rule at most, apart from vectors that test the check order of MED-2.

**`kind: "messages"`.** The receiver in `direction` (`D->S` or `S->D`) is the implementation under test. `input` is a list of steps and `expected` has one entry per step.

- A step has `from` (`D` or `S`) and either `text`, one text message exactly as sent, or `hex`, the bytes of a message. `hex` is a binary message unless the step says `"frame": "text"`, used for invalid UTF-8.
- A step from the side under test replays its own local decision. Its expected result is `sent`: it must emit this message.
- `preconditions.session` is `open` or `negotiating`. `negotiated` holds the selected profile of an open session, whose `sid` is `s1`. `server` or `offer` holds the peer data for a handshake. `state` holds the opened high-water marks, the active turn and its live stream. Without `state` the session has opened nothing.

| Result | Meaning and extra members |
|---|---|
| `accept` | Processed. `media` holds decoded fields: `samples` is the frame size and `end` the exclusive end of the frame before trimming. `valid_samples` and `trimmed_samples` report an end control. `selected` holds negotiated values and `restored_turns` the turns whose context S restores. `replies` holds messages that must follow at once. |
| `discard` | Counted and ignored. |
| `cancel_turn` | The turn is fenced and `cancel` with `reason` goes out. The session stays open. |
| `close` | Fatal error `code`, then WebSocket close `close`. |

**`kind: "admission"`.** `input` is an HTTP request or a revocation, `expected` an HTTP status or a close. `preconditions` lists what the listener knows. Header names are lower case.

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

The manifest lists the SHA-256 of `lifecycle.md` and of each vector file. Its `digest` is the SHA-256 of that list in `shasum` format, sorted by path:

```sh
cd contracts/v1 && LC_ALL=C shasum -a 256 lifecycle.md vectors/*.json | shasum -a 256
```

A change to any listed file needs a new `vector_revision`, and a changed rule or outcome a new `contract_revision`.
