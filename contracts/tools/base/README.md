# SV-023 · Base methods, interface 1

Refines [services-v1.0](../../services/README.md) for `status` and `volume`. No wire
additions. No capability is enabled in production by this folder. Pins and examples
are in [cases.json](cases.json).

| Method | Class | `args` | `data` on `ok` | Readback |
|---|---|---|---|---|
| `status` | read | none | `level`, current volume in percent, optional `battery` in percent and `charging` | |
| `volume` | mutation | `level`, absolute percent | optional `level` | `status` |

S sends a `call` without `turn`, D answers with one `result`. Both need `tools` and hold
at most 8,192 bytes. Apply the frozen voice schema and ENV bounds first, then the
definitions `<method>.args`, `<method>.ok` and `accepted` in
[methods.schema.json](methods.schema.json). Check that every number in `args` is spelled
in digits before converting it. S reads no other member of `data`, so a later revision
can add some.

**Battery.** `battery` is left out while D has no measurement. `charging` is true while the
cable supplies D, so a full battery looks the same. S treats a `battery` out of range as
missing. Both came with SV-072, and an older D or S works without them.

**TTL.** `ttl_ms` on the wire is what is left of the 1–30,000 ms budget at handoff. S
takes no answer at or after that deadline. S never sends an operation twice, which is
stricter than the E2 window.

**Outcomes at S** are listed under `answers`. D stores nothing when it refuses (E3), so
to a sender without resends a refusal means `failed`. `pending` and a malformed `ok`
settle nothing. A mutation without a definitive answer is `unknown` at the deadline.

**Readback.** An unknown mutation keeps further calls of its method `busy` until a
`status` call that was reserved for that operation returns `ok`. The operation itself
stays `unknown`. A repeated request for it returns that.

**Restart.** See `restart` for the S side of an operation that was open when S stopped.
SV-025 owns durable S records and D's checkpoint stays with the device owner. Scope epochs
restart with the process, so durable records need their own revocation boundary.
