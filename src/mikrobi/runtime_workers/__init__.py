"""SV-052 W1 interface 3. Import Workers from .pool.

Pre: one pool per service and clock, entered before sessions and closed after
them. Bind a device session on its own loop. Supply only reviewed short
effects with a proven worst case below 20 ms, including native cleanup.
No I/O, blocking waits, detached work or direct session effects in that set.
Use lease.post for callbacks. Register one trusted importable module-level
blocking effect per pool. It must own no descendants or external side effects.
Neither registration nor code selection comes from a client.

Post: try_acquire during turn work returns a single-use lease or refuses
without submission. No overflow queue. The deadline covers scheduling too.
Unknown callables, demo sessions, stale tokens and surplus work are refused.
The session fence dispatches cancellation synchronously. A dispatch still
queued then can never enter user code. Its executor credit lasts until drain.
Successful join means local exit or withdrawal and delivery of accepted live
callbacks. Expiry raises WorkerTimeout, a TimeoutError, even when exit remains
unverified. Its fence is already in place then, and the joining task gets that
one request as the timeout. Any other cancellation of it stays CancelledError.
The pool retains ownership through exit and the session retains its stop
barrier. Failed replacement leaves reclamation unavailable.
Retirement seals the stream before replacement. Old work can neither enter
from the executor queue nor fail a successor. Only a live original fence
can propagate a worker fault or timeout. Both work and cancellation limits
reserve wake, dispatch and join time, so 100 ms fires at 60 ms. Forcing cleanup
does not shorten the peer's acknowledgement window when local teardown completes
within budget.

Invariants: each reservation counts against its lane through exit, even if a
joiner is cancelled. Only the session child starts work. The session cannot
settle while any started job is live. A child process runs once and is replaced
only after wait. Replacement is pool maintenance and cannot authorize work.
Server trace samples are per attempt. An abort that finds a slot reserved or
its replacement pending makes reclamation applicable. The marker needs both the
turn's join and the last slot's return. A lost slot leaves it null.
"""
