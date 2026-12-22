"""SV-014 interface 2. Use client.open_gateway once around all device sessions.

Pre: one loop, injected HTTPS chat-completions URL, one AccessControl and
the session clock. Await gateway.stream inside TurnWork with a live turn
fence and a Prompt built for that exact fence and device scope. Supply only
owner-authorized function definitions. The synchronous text sink checks the
fence and returns False on pressure. It never waits or performs a tool action.

Inv: no demo, no queued admission. One paid attempt per admitted turn,
including failures. No model recursion. Reserve both device and household
usage before HTTP dispatch. Never share cookies or response state. Cancel
closes only this attempt and never claims remote acknowledgement. The
service closes after all turns join.

Post: the sink may have seen partial text on failure. Only success returns
tool proposals, after finish, [DONE], object validation, settlement and a
final liveness check. SV-023 must recheck the fence, schema and authority
before any effect. SV-015/017 mark the first finalized segment separately.

Once an attempt has started, every failure ends the turn. The step that
detects it fences first, before the response closes or anything yields, and
counts at most one timeout. A caller that catches GatewayError after that
holds a dead fence. Refusals before the attempt leave the turn usable.
The first accepted POST body write marks reply dispatch and makes usage
uncertain until confirmed. Bind the request to its connection only until
aiohttp releases it. Cancel dispatch requires aborting an attached transport,
so a provider that already hung up leaves the dispatch marker null. No send
means no provider dispatch, cancellation or usage.

The turn never awaits cleanup. The service owns the deadline timer, stream()
unwinds in one ready pass and the service keeps the household and process
slot until connection_lost and joins that on exit. Until then the next turn of
this household is refused as busy. Addresses are tried in order, because
racing them would make a cancelled turn join the losers.

DNS belongs to the single-endpoint service. At most one native lookup may
be outstanding. Turns only wait for its result. On a resolver timeout stop
submitting for this service lifetime because cancellation of a native lookup
cannot prove that its thread has exited.
"""
