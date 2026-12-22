"""SV-019 interface 2. Single owner on the SV-006 event loop.

Pre: native() in .admission takes an exact listener, raw target and repeated
headers from a bounded HTTP parser. Only the trusted transport sets secure.
Validate WebSocket framing at the listener and disable compression. The
owner must check all older sockets on admission or directory changes.

Post: return a Denial with HTTP status and optional retry_after_s or authorize
101 with SUBPROTOCOL. Check ownership before writing 101. Call upgraded()
synchronously when the transport takes 101. Only this first commit starts
the five-second hello window. The context owns the admission through session
exit and releases it even on cancellation.

Inv: feed all frames to receive until ack commitment, including input during
a blocked write. Use raw_text=True only for undecoded text frames. On a
valid offer run send_ack(socket) once in the owner's task group. Its 250 ms
window starts at Socket.send and covers both commitment and drain.

Only when opened is available may the owner start session work. Give SV-006
the same admission and peer.session_socket exclusively. Input is live at
ack commitment. Session writes wait for successful ack drain before entering
the underlying socket. Failure wakes waiting writers without sending.
Check on identity changes even while idle. Closed is terminal. The synchronous
finish callback sends a best-effort error only if the writer is available,
aborts with the given code and wakes I/O. On transport loss leave the context.

The injected SID source must issue fresh unpredictable opaque names. UTC
comes from the trusted owner clock. The SV-022 lookup is synchronous, scoped
and read-only. Only SV-022 may confirm or consume a record after hello.
"""
