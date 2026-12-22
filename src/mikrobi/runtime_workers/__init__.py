"""SV-052 W1 interface 1. Import Workers from .pool.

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
Cancel synchronously fences delivery. Join observes actual local completion.
A worker fault or work deadline fails its live turn without exporting details.

Invariants: each reservation counts against its lane through exit, even if a
joiner is cancelled. Only the session child starts work. The session cannot
settle while any started job is live. A child process runs once and is replaced
only after wait. Replacement is pool maintenance and cannot authorize work.
Server trace samples are per attempt. Only the last exit after an abort
publishes reclamation. The session owns the final local-stop marker.
"""
