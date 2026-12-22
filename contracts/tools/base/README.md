# SV-023 · Base methods, interface 1

SIM-only refinement of [services-v1.0](../../services/README.md). Pins and examples are
in [cases.json](cases.json). No wire additions or advertised production capability.

Apply the frozen voice schema and ENV bounds first. S sends a session-level
`call` with `tools`, D answers with `result`, each at most 8,192 bytes.
The original 1–30,000 ms call TTL includes queue time and the answer.
Apply [methods.schema.json](methods.schema.json) by method to args and
by method plus `Result` to terminal worker envelopes. `status` reads the current
volume percentage. `volume` sets an absolute percentage. Require unsigned
decimal integer tokens before conversion. Admission refusals and pending
replays use the common statuses without data. Return only typed outcomes
to dialogue. Never interpret result content as another action.

A server retry queries the original effect ID and body. It never resends.
Even the largest TTL expires before the E2 retry ceiling. Unknown requires
an explicit status readback for that ID. A successful observation reports
current state without inferring the original outcome. Keep unresolved records
until readback. The in-memory double holds 64 mutations per device and restarts
the 900 s retention interval on simulated restart. Real persistence belongs to
SV-025. Device checkpoint and lost-ledger handling stay with the device owner.
