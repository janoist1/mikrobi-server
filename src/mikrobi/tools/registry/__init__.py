"""SV-023 interface 1. One Registry per service and board, called only on the event loop thread.

Owner obligations
* Build Peer from the admission, the selected capabilities, the device's `capabilities` message
  and the household policy. Pass a new Peer when any of them changes. Never derive it from a call.
* Pass AccessControl.is_current as `current`. Pass a `live` test per call that is bound to the
  turn or socket fence of the intent. Both are pure and nonblocking.
* `run` never repeats, also not after a process restart. Draw it at random. IDs start with it.
* Pass argument and result text as received. A JSON round trip hides `-0` and duplicate members.
* `send` hands one control to the peer's ordered writer without blocking. False means that nothing
  was or will be written. If it raises, the device may still get the call.
* Answer UNKNOWN with a readback, see `unresolved`. Never reserve the same intent again.

Guarantees
* Scope, board, currency, capability and policy are checked before any lookup, and again before
  the handoff. A ledger is keyed by (household, device). Only the same whole scope sees outcomes.
* A refusal stores nothing. A reserved operation is handed over at most once, strictly before its
  deadline and only while its intent is live. Nothing here ever resends.
* Per device and mutating method at most one operation is open or unresolved. Others are BUSY.
* The first terminal outcome is final. Without a definitive answer a claimed mutation is UNKNOWN
  at its deadline. An answer observed before the deadline counts, a later one does not.
* The call carries the TTL that is left at handoff, never more than was reserved. From then on our
  deadline is 1 ms later than that TTL, because the clock counts whole milliseconds and the device
  gets its window in full. Transport delay is not compensated. A readback follows the expired call on the same ordered writer.
* Every method first applies due deadlines. `expire` only frees the memory of idle devices.

State lives in this process. SV-025 adds the durable record before any lasting effect is enabled.
The volume is none: SV-072 sends it as an absolute value, after a read of the present one.
"""
