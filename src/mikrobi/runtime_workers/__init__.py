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
unverified. Work that raised or a lost process raises WorkerFailed, without
detail. The turn is already fenced then, and the joining task gets that one
request as the failure. Any other cancellation of it stays CancelledError. A
lease cancelled or retired first reports only its exit, not its outcome.
The pool retains ownership through exit and the session retains its stop
barrier. Failed replacement leaves reclamation unavailable.
Retirement seals the stream before replacement. Old work can neither enter
from the executor queue nor fail a successor by raising, crashing or passing
its work deadline. If its exit cannot be verified within the 100 ms limit, the
whole turn fails. The lease acts on that at 70 ms (RETIRED_MARGIN_US), and a
joiner resumes after it. If its owner also cancels the lease, before or after,
that limit stands and acts 60 ms early like any other.
Posted callbacks follow the session's rule for effects instead: one that
starts live and raises fails the turn, even if it retired its own stream.
Work and cancellation limits act 60 ms early (JOIN_MARGIN_US), which covers a
late wake and a join inside gather or a TaskGroup. A 100 ms limit acts at 40 ms,
and admission refuses a deadline 60 ms away or less. If a worker has not been
seen to exit 60 ms after an abort, the socket closes with 1011. After the last
exit the turn has three ready passes to join. They start inside the 100 ms and
the socket ends at most one 10 ms pass after it. Only work that ended in time
leaves the peer its acknowledgement window.

Data channel: Workers(linked=work) and bind_linked give a LinkedLease, whose
link is one private byte stream to its child, for example audio in and partial
results out at the same time. Work gets the other end as its only argument.
The link has no name and no write buffer: send holds its caller while the child
stalls. Each send and receive gives the loop at least one pass, and one more
after each socket call of at most 64 KiB, so a busy child delays no fence, cancel
or expiry. The last step of a receive also copies the whole frame once: keep
frames small, 256 KiB took about 10 us on the development machine.
Frames are the caller's. receive returns exactly the size. An end before the
first byte of it returns b"", an end after some raises ConnectionResetError and
drops them. The end of the stream is no proof of success, only join is: whole
reads made while the child still ran were delivered, whatever its exit says.
Cancel, retirement, expiry, failure and the turn fence close the link in their
own step, drop what was not read and wake a pending receive, which returns b"".
After an exit verified as successful up to 1 MiB of last bytes stays readable
while the lease's fence is live. A longer tail is dropped whole and receive
raises. Bytes left by a cancelled receive count too. Once the stream retired or
the turn ended nothing more is delivered, and the bytes are freed by the next
receive or with the lease. Any other exit drops the tail at once. One child, one
link, one lease: a child whose lease was handed out but never started is
replaced, not reused.
The deadlines of a lease and of its session's abort are times of one clock. If the
session's clock has another origin than the pool's, give it to bind_linked.
Workers(warm=hook) runs a synchronous function of the same module in each child
before it is offered. Its result is dropped. A hook that raises, exits, needs over
5 s or returns an awaitable or a generator makes the child unavailable.

Invariants: each reservation counts against its lane through exit, even if a
joiner is cancelled. Only the session child starts work. The session cannot
settle while any started job is live. A child process runs once and is replaced
only after wait. Replacement is pool maintenance and cannot authorize work.
Server trace samples are per attempt. An abort that finds a slot reserved or
its replacement pending makes reclamation applicable. The marker needs both the
turn's join and the last slot's return. A lost slot leaves it null.
"""
