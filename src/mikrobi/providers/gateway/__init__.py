"""SV-014 interface 1. Use client.open_gateway once around all device sessions.

Pre: one loop, injected HTTPS chat-completions URL, one AccessControl and
the session clock. Await gateway.stream inside TurnWork with a live turn
fence and a Prompt built for that exact fence and device scope. Supply only
owner-authorized function definitions. The synchronous text sink checks the
fence and returns False on pressure. It never waits or performs a tool action.

Inv: no demo, no queued admission. One paid attempt per admitted turn,
including failures. No model recursion. Reserve both device and household
usage before HTTP dispatch. Never share cookies or response state. Hold the
slot through response close. Cancel closes only this attempt and never
claims remote acknowledgement. The service closes after all turns join.

Post: the sink may have seen partial text on failure. Only success returns
tool proposals, after finish, [DONE], object validation, settlement and a
final liveness check. SV-023 must recheck the fence, schema and authority
before any effect. SV-015/017 mark the first finalized segment separately.

On timeout, terminal provider error or sink refusal, fence synchronously
before closing the response or detaching the cancellation hook. Count one
timeout per attempt, including a stalled read before response headers.
The first accepted POST body write marks reply dispatch and makes usage
uncertain until confirmed. Bind the request to its connection only until
aiohttp releases it. Cancel dispatch requires aborting an attached transport.
No send means no provider dispatch or usage. Hold the household and process
slot until both turn-side settlement and connection_lost after abort. The
service owns reclamation. The turn never waits for transport loss and the
voice peer retains its full acknowledgement window.

DNS belongs to the single-endpoint service. At most one native lookup may
be outstanding. Turns only wait for its result. On a resolver timeout stop
submitting for this service lifetime because cancellation of a native lookup
cannot prove that its thread has exited.
"""
