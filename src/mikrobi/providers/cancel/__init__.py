"""SV-054 interface 3. Import Qualification from .qualify, contained from .contain.

Qualification measures one abort of one live turn and judges it. Tests use it
with provider doubles, PR-022 with each approved provider.

    probe = Qualification(clock, socket, classify, census)
    session = Session(probe, clock, ...)          # the probe is the session's socket
    ...                                           # start a turn, stall it at the stage
    report = await probe.measure(session, witnesses, lambda: session.peer_cancel(turn, ack))
    assert not report.failures

Pre: a live turn with its providers at the stage under test, on the session
loop. One Witness per provider class that holds a request, no other: a witness
whose class shows no dispatch fails, and so does a class with any cancel marker,
even a null one, without its dispatch. A witness observes the transport, link,
thread or process itself and never the return of the hook. Omit the trigger if
the turn aborts by itself, for example at a provider deadline. A turn or socket
that is already aborted is refused. Start no further turn before measure
returns, 1 s after the abort.

census counts the local work that no session turn joins: tasks, executor jobs,
busy threads and child processes. A task, thread or child that was there before
the turn is left out only on evidence that it is idle now. A replacement of a
killed child has the 1 s target and is left out too. Four things escape it.
An old task that was woken and awaits again at the same line looks idle.
A pending timer has no public list, so it shows only once it runs. A child is
seen only if the SV-052 pool or subprocess.Popen started it during the turn, so
multiprocessing, posix_spawn, fork and older children outside the pool are not.
An adapter that starts one needs a witness for its exit.
Threads of native code, such as those of a speech SDK, are not in
threading.enumerate(). For them the witness must be the stop acknowledgement of
the SDK or the exit of the process that holds it.

A name lookup that a service shares among its turns cannot be stopped and is
accepted: at most one per endpoint, without turn data and without a dispatch.
Report it as `lookups` only if the shared resolver of the service started it for
its configured endpoint. Any other lookup is work. It stays visible in
`accepted`, because a thread does survive.

Post: one Report in microseconds from local receipt. It keeps apart the fence,
the join of the turn, the exit of the last local worker of each provider, the
dispatch that the hook claimed and the one that the witness saw. The provider's
acknowledgement and completion are numbers only if the adapter exposed them,
otherwise `unknown`. An unknown completion never fails the report, because no
local observation can settle it. Its operation ID goes to `uncertain`, for a
readback by the owner of that effect outside the turn. Never repeat it blindly.

A report fails if any local step or dispatch is later than 100 ms, missing or
before the receipt, if a hook claims what its witness did not see by then, if
the step from the receipt to the last hook blocks the loop for more than one
ready pass, if an aborted socket keeps a write or its reader, if any census up
to 1 s finds work after the limit, or if anything of the turn is published after
the receipt. A late result that its consumer refused is not published. consumer
wraps a function that returns whether it took the result.

Limits: the first census runs at 60 ms so that it still ends inside 100 ms after
a 20 ms late wake and two 10 ms ready passes. Later ones follow every 1 ms or as
the loop allows. Work that fits between two of them can escape. What an adapter
does in the abort step after its last hook is not part of the blocking time.
Outside that scheduling envelope a report can fail without a provider fault.

contained runs a blocking provider call that cannot be interrupted in the
terminable SV-052 child. Killing the child also drops its provider connection,
so the kill is the remote dispatch. This process cannot see whether the call had
connected by then, so the marker says that it can send nothing any more. It is a
number only if a child was started and the pool has not seen its exit. With
nothing to cancel it is null, and an abort before the call took its provider
class leaves none. ContainmentError means that no child was started, also for two
calls of one class at once. If only the caller is cancelled, contained stops the
child and holds the hook until its exit was seen.
"""
