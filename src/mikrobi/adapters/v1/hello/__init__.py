"""SV-019 interface 4. Single owner on the SV-006 event loop.

Pre: native() in .admission takes an exact listener, raw target and repeated
headers from a bounded HTTP parser. Only the trusted transport sets secure.
Validate WebSocket framing at the listener and disable compression.

Request. native() yields a Denial with HTTP status and optional retry_after_s
if the request is already hopeless, otherwise a Handshake. That one is only a
prepared attempt. It holds no slot, quota or timer and leaves the live session
of the same principal alone, so EOF or cancellation has nothing to undo.

Commit. Prepare the whole 101 with SUBPROTOCOL and check that the transport is
still open. Then call upgrade(write_101) once. In that one loop step it runs
ADM-1 to ADM-5 on the current records, replaces the older admission, calls
write_101 to hand the response to the transport, charges quota and starts the
five-second hello window. write_101 must not suspend or fail. A Denial means
that nothing was written, charged or replaced. Answer with its status, which is
the only place that reports 503. If two attempts cross, the later 101 wins.
A later expiry of the credential does not end an upgraded session.

Own. peer.admission exists from the 101 on. Directly after upgrade() and before
the first receive() the owner calls check() on all older sockets, as on every
directory change, even while idle. That closes a replaced one with 1008.

Inv: feed all frames to receive until ack commitment, including input during
a blocked write. Use raw_text=True only for undecoded text frames. On a
valid offer run send_ack(socket) once beside the reader. Its 250 ms window
starts at Socket.send and covers both commitment and drain. The write itself
belongs to the native() context, which aborts and joins it on exit. The
transport checks allowed before writing and reports commitment immediately.
Once written, even a drain timeout in that same loop step carries the sid.

Only when opened is available may the owner enter peer.session.open().
That one SV-006 session can process input at commit. Its bounded writer
keeps frames queued until successful ack drain, then starts the ordinary
write window at dispatch. Cancellation retains its own cutoff from local
detection throughout the handoff. Failed drain permits no session output.
Closing synchronously fences the turn, purges output and dispatches provider
cancellation exactly once before transport teardown. Closed is terminal. The synchronous
finish callback sends a best-effort error only if the writer is available,
aborts with the given code and wakes I/O. On transport loss leave the context.
Leaving aborts a socket that send_ack() got and nobody closed yet with 1011.

The injected SID source must issue fresh unpredictable opaque names. UTC
comes from the trusted owner clock. The SV-022 lookup is synchronous, scoped
and read-only. Only SV-022 may confirm or consume a record after hello.
"""
