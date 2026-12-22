"""SV-019 interface 1. Single owner on the SV-006 event loop.

Pre: native() in .admission takes an exact listener, raw target and repeated
headers from a bounded HTTP parser. Only the trusted transport sets secure.
Validate WebSocket framing at the listener and disable compression. The
owner must check all older sockets on admission or directory changes.

Post: return a Denial with HTTP status and optional retry_after_s, or write
101 with SUBPROTOCOL immediately on entering the context. Start no session,
media or provider work until opened is available. The context owns the
admission through session exit and releases it even on cancellation.

Inv: one complete hello before the five-second deadline. Feed all input to
receive until ack commitment, including input during a blocked write. Use
raw_text=True only for undecoded text frames. Immediately pass the returned
text and allowed, committed to Socket.send. On successful return call
drained. Commit and drain share the 250 ms write window. Start the session
with the same admission only after commitment. Check on identity changes
even while idle. Closed is terminal. The synchronous finish callback sends
a best-effort error if writable, aborts with the given code and wakes I/O.
On transport loss leave the context. The caller owns normal socket shutdown.

The injected SID source must issue fresh unpredictable opaque names. UTC
comes from the trusted owner clock. The SV-022 lookup is synchronous, scoped
and read-only. Only SV-022 may confirm or consume a record after hello.
"""
