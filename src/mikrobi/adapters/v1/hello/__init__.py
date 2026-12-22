"""SV-019 interface 3. Single owner on the SV-006 event loop.

Pre: native() in .admission takes an exact listener, raw target and repeated
headers from a bounded HTTP parser. Only the trusted transport sets secure.
Validate WebSocket framing at the listener and disable compression. The
owner must check all older sockets on admission or directory changes.

Post: return a Denial with HTTP status and optional retry_after_s or reserve a
slot and quota. Call upgraded() as the final check in the synchronous 101
commit step, after all fallible preparation. Revalidate the exact presented
generation at this step, including expiry during rotation. A later expiry
does not end an upgraded session. Only True authorizes 101 with
SUBPROTOCOL, charges quota and starts the five-second hello window. On loss
of admission refuse with 401. Never repeat the commit. The context releases
the slot and any unspent reservation on exit, including EOF or cancellation.

Inv: feed all frames to receive until ack commitment, including input during
a blocked write. Use raw_text=True only for undecoded text frames. On a
valid offer run send_ack(socket) once in the owner's task group. Its 250 ms
window starts at Socket.send and covers both commitment and drain. The
transport checks allowed before writing and reports commitment immediately.
Once written, even a drain timeout in that same loop step carries the sid.

Only when opened is available may the owner enter peer.session.open().
That one SV-006 session can process input at commit. Its bounded writer
keeps frames queued until successful ack drain, then starts the ordinary
write window at dispatch. Cancellation retains its own cutoff from local
detection throughout the handoff. Failed drain permits no session output.
Check on identity changes even while idle, before the replacement reads hello.
Closing synchronously fences the turn, purges output and dispatches provider
cancellation exactly once before transport teardown. Closed is terminal. The synchronous
finish callback sends a best-effort error only if the writer is available,
aborts with the given code and wakes I/O. On transport loss leave the context.

The injected SID source must issue fresh unpredictable opaque names. UTC
comes from the trusted owner clock. The SV-022 lookup is synchronous, scoped
and read-only. Only SV-022 may confirm or consume a record after hello.
"""
