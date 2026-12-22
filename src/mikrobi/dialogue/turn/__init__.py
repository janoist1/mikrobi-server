"""SV-017 turn interface 1. Import Dialogue from .turn and the ports from .ports.

One Dialogue per device session. It makes one TurnWork per turn:

    talk = Dialogue(session, clock, jobs, scope, gateway, voice, recognize, listener)
    turn = talk.listen(wire, manual=False)       # a listen_open
    turn = talk.greet(wire)                      # a wake_event(greeting=true)
    fence = session.start(number, turn, wire.cancel(Cancel.TIMEOUT))

Preconditions
    `jobs` is a task group that outlives the session. It holds only timers.
    The adapter (SV-021) implements Wire for this turn, validates every control
    and calls the turn through Session.post, so that an error fails the turn:
    hear(audio) for accepted packets and silence in order, stop(audio, windows)
    with all that the device's own listen_close released.
    A provider that fails after it started has fenced the turn (SV-012, SV-014,
    SV-015). It may report that with its own error or as CancelledError, which
    nothing here catches. A provider that refuses has changed nothing.
    One model stream is at most 8,192 bytes of text and 20 s (SV-014).

One path. A turn is one coroutine from capture to turn_end. Its position in the
code is its state, and each step runs only after the one before it returned:

    capture  -> close the upload -> recognize -> transcript -> intent
    empty    -> turn_end(empty)                               no reply
    call     -> "Igen?"            -> turn_end(ok, listen)    no model
    farewell -> "Rendben, szia!"   -> turn_end(ok, sleep)     no model
    question -> [filler] -> answer -> turn_end(ok, listen)

`next` is idle instead of listen after a manual upload.

Invariants
    Only the session decides who is live. Nothing here keeps a second copy.
    The model gets at most one attempt, and none for greeting, empty, call or
    farewell. It is offered no tools.
    At most one filler per turn, only while no segment of the answer exists
    2.5 s after the upload closed. Its stream has its own role and drains
    before the answer opens. A filler alone never makes a turn `ok`.
    At most two synthesis requests are open: the segment being read and the
    next one, a filler included. No task or queue here holds PCM.
    A sentence enters the history when the device has played its last sample.
    This is derived from the reported position, so no cancelled turn has to
    clean up, and the report in a late `cancelled` still counts.

Every ending is defined
    No speech in 8 s of upload      listen_close(timeout), turn_end(empty, idle)
    Speech without words            turn_end(empty, listen), the second time idle
    Upload 2 s behind the clock     cancel(timeout)
    Upload with missing media       cancel(media_gap)
    Recognizer fails                cancel(timeout)
    Model refuses for 1 s           spoken apology, turn_end(failed, idle)
    Model fails after its start     cancel(timeout)
    Answer without a sound          spoken apology, turn_end(failed, idle)
    Speech refuses for 1 s          canned phrase: turn_end(failed), answer: cancel(timeout)
    Speech fails after its start    cancel(timeout), also in a filler
    Filler refused                  no filler
    No reply audio after 30 s       cancel(timeout)

Cancellation. The fence cancels the coroutine and its children in one step.
None of them awaits anything while it unwinds. Timers are cancelled without a
join and carry no effect past the fence. A Dialogue keeps only the history, the
last quiet moment, whether the last upload was empty and the phrase rotation.
"""
