# SV-033 · Tuning of the hearing, interface 1

Refines [services-v1.0](../../services/README.md) for `audio.get` and `audio.set`, with everything that
[contracts/tools/base](../base/README.md) says about a `call`, its TTL, its outcome and its readback. No
wire additions. Pins and examples are in [cases.json](cases.json), shapes in
[methods.schema.json](methods.schema.json).

| Method | Class | `args` | `data` on `ok` | Readback |
|---|---|---|---|---|
| `audio.get` | read | none | `revision`, `values` | |
| `audio.set` | mutation | `revision` and either `name` with `value`, or `factory`: true | `revision`, `waits`, and `value` after a `name` | `audio.get` |

**Values.** D lists what it has, at most 16. Each one has `name`, `unit`, `value` (in force), `wanted`,
`default` (of the image), `min`, `max` and `step`. All of them are integers of 16 bits. A value is allowed
if it is the default, or a multiple of `step` from `min` to `max`. S skips names that it does not know.

| `name` | `unit` | What it is |
|---|---|---|
| `speech_gain` | `percent` | Digital gain of the speech for S, behind the amplifier of the codec |
| `hold` | `ms` | How long D hears nothing after its own sound |
| `wake_gain` | `percent` | Digital gain of what the wake models hear |
| `wake_a`, `wake_b` | `permille` | The score that the phrase of `model_a` or `model_b` has to pass |

Noise suppression is not offered, because it ruins the wake detection.

**Revision.** An uint32 that names the wanted values. Equal values have an equal revision, so it says
nothing about order. D refuses an `audio.set` with another one as `invalid`, like an unknown name, a wrong
type or a value that is not allowed, and changes nothing.

**When it applies.** Not from the begin of a question to the end of its reply. Outside of that D answers when
the value is in force. Within it D answers at once with `waits`: true and the `value` that is still in force,
and `wanted` counts afterwards.

**Lifetime.** Until D restarts. D writes nothing to its flash. A new session changes nothing.
