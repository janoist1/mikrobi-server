"""SV-022 interface 3. One Owners registry per device listener process, on its loop.

Rules ADM-5, ADM-6, SES-1, SES-3, SES-4, RES-1 to RES-4 and J3 of the frozen v1.0
contract. Import Owners from .ownership, Exchange and DurableJobs from .records and
Media from .telemetry. Pass owners.lookup to native() of hello interface 4.

Composition, in this order:

    async with native(..., lookup=owners.lookup) as peer:      # or a Denial
        denial = peer.upgrade(write_101)                       # or answer the denial
        owner = owners.claim(peer)                             # None: close with 1008
        with owner:
            socket = owner.guard(transport)                    # always, even if it has ended
            ... peer.receive(hello), await peer.send_ack(socket)
            owner.bind(peer.session)                           # at ack commitment
            async with peer.session.open(): ...

The first three calls belong in one loop step. The 101 already voids the older admission,
so its owner can do nothing more, but only claim ends it. A prepared or denied attempt
touches nobody.

Claim. Pre: the 101 is written, nothing received yet. None means that the admission is
no longer the current one. The 101 is out by then, so close the transport with 1008, also
if claim raises. No other owner is harmed. Post on success: the older socket of the
principal has ended before claim returns. Its gate is shut, its record is stored, its
turn is fenced, its transport is aborted with 1008 and it says itself that it is over.
Without that proof the claim raises and the older owner stays registered, so nobody
else gets in either. If the older one has not wrapped its transport yet, its guard()
aborts it. Inv: at most one owner per principal can write, confirm, remember, report or
look up. An ended owner never becomes live again. Join of its cancelled local work
follows inside the FEN-7 budget and cannot emit anything.

finish. All output passes the guard except the last error message. The gate is shut by
then, so `finish` writes that message to the raw transport, at best effort (ERR-1), and
calls abort(code) of the guard.

check(). Call it after every directory change (ADM-6). It ends each owner whose
admission is no longer current and deletes the records of every void scope.

Record. Post: a session leaves one only if its hello_ack was committed and its scope
still holds. It has the scope, the last turn whose turn_end, cancel or cancelled the
transport took, and the text of exactly those turns. Never media, calls, unsent speech
or an unfinished turn. Inv: at most 60,000 ms old, equality included, on the registry's
one monotonic clock. Bounded in turns, bytes and records per principal. Memory only, so
a restart forgets everything. Run owners.expire() in a task to erase unused text too.

lookup. Pre: the calling scope has a claimed owner before its ack. Post: True only for
a record of the identical scope, epoch included, in time, with an offered turn that is
not above the recorded one. It changes no record. Every other offer looks the same.

Session names. The guard refuses a sid that is live or still has a record. A spent or
expired one is forgotten, so beyond that SES-1 rests on an unpredictable `new_sid`.

confirm(). Call it for each valid client message after hello, except a fatal error.
The first one spends every older record of the scope if this session resumed one. A
fresh or expired session spends none, and a replaced one cannot.

remember(turn, exchange) keeps the text for a later resume. Repeat it for the latest
turn, for example with what was really heard after a cancel. It is acknowledged only
once that turn's end is committed. Text above the byte limit is refused and leaves a gap.
Nothing from before a gap is restored after it. context has what this session itself
resumed.

end_conversation(turn, farewell=...) erases no older text, it sets a mark at that turn. An
offer at or above the mark gets nothing from before it, inherited text included. After a
farewell it gets nothing of the turn itself either, whatever is remembered later. An offer
below the mark gets exactly the turns up to the offered one. The latest mark at or below
the offer counts. Call it before or in the step in which the turn's end is committed.

forget() blanks all text of the scope up to now, in this session and in every record, also for
an offer below a mark and also after the end. The turns stay, so an offer is still accepted.
owners.forget(ours) does it for every scope that `ours` names, connected or not.

follow(present) dates the record. present() gives the activity of the live conversation,
and a new object once that one has ended. The text of a record is as old as the last
activity of its own conversation: that of a lower offer ended at the next mark, and what an
unfinished turn began does not count for it. A session without an activity hands on the time
that it inherited, so no number of reconnects renews anything. idle_us is that age for
`context`. The age never refuses an offer: resume_state and the jobs do not depend on it,
and the dialogue that takes the context ends it.

jobs(store) plans J3 for the owner's own scope. Every retained job is resent, also at an
equal revision and in a terminal state. Only one that the device holds at a future
revision needs job.status first (J2). The offer never moves a durable revision.

health() and timing() raise ValueError for a breach of ENV-6 or SES-4. The adapter
answers with fatal invalid_control. Their records and server_record() carry a process
local session number and join with PR-002. The harness adds run, attempt and context.
No sid, scope, text or uptime leaves in a record.

The registry clock spans all sessions and never restarts while records exist. All calls
are synchronous and belong to the owning loop, apart from expire() and the socket.
"""
