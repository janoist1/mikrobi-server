"""SV-017 turn interface 3. Import Dialogue from .turn and the ports from .ports.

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
    It calls drained() in the step that takes the device's confirmed drain of a
    reply stream. Without that call a farewell is over when its play() returns.
    A provider that fails after it started has fenced the turn (SV-012, SV-014,
    SV-015). It may report that with its own error or as CancelledError, which
    nothing here catches. A provider that refuses has changed nothing.
    After either, nothing goes on before it has seen that the turn is live.
    One model stream is at most 8,192 bytes of text and 20 s, or 60 s for a tale (SV-014).
    Every phrase of ours is one segment, so it is refused before its stream opens.

One path. A turn is one coroutine from capture to turn_end. Its position in the
code is its state, and each step runs only after the one before it returned:

    capture  -> close the upload -> recognize -> transcript -> intent
    empty    -> turn_end(empty)                               no reply
    "wait", "I am thinking" -> turn_end(empty, listen)        no reply, nothing is lost by it
    call     -> "Yes?"             -> turn_end(ok, listen)    no model
    farewell -> "All right, bye!"  -> turn_end(ok, sleep)     no model
    stop     -> "All right."       -> turn_end(ok, idle)      no model, the conversation stays
    command  -> what it answers    -> turn_end(ok, listen)    no model
    say it again -> the last answer -> turn_end(ok, listen)  no model
    command with GoOn -> a tale or its next part, if there is one, in place of what it answers
    question -> [filler] -> answer -> turn_end(ok, listen)
    question while `talk.refusal` tells why not -> those words -> turn_end(ok, idle)  no model
    tempo    -> "I will slow down." -> turn_end(ok, listen)    no model
    a yes or no to what a tool asked back is a question that needs no model

A question gets a Plan first (plan.py): a tale is a reply of the kind `story` with its own style,
length and note to the model. Tempo changes end with the conversation (SV-031).
A yes or no to a tool comes before the plan. Such an answer changes neither the game nor the tale
that it comes between, and what a tool says is never a part of a tale (SV-032). If the model used
a tool and also wrote words and a report, the report counts. Otherwise an open riddle stays open.

`next` is idle instead of listen after a manual upload. Nothing but "wait" in one goes to the
model as before, but in a game it gets a kind sentence, and the question stays open.

How long a silence ends an upload depends on what was said last and on the running game
(moment.py, SV-083). The numbers are in media/endpoint/policy.py.

Invariants
    Only the session decides who is live. Nothing here keeps a second copy.
    The model gets at most one attempt, and none for greeting, empty, call,
    farewell, stop or a command. It is offered the functions of `tools` (SV-032), if there are
    any and they fit beside the question and the note of the Plan. The history, and what
    stands in front of it (SV-060), get the room that is left. What the model proposes
    goes to tools.run() once, after its text, and the result is spoken as it is.
    `talk.look` may tell facts for one question (SV-075, the weather). It runs in the task of the
    model before its request, so a cancel ends it and a filler can bridge it. No tale asks for it.
    `talk.command` judges each question first. Its work runs inside the turn, so a cancel
    can come before or after its effect. Neither the command nor its answer enters the
    history, and no Plan is made for it: an open riddle stays open, and a tale can go on
    after it. Only for GoOn ("go on, but louder", "tell a tale, but quietly") the same turn
    goes on with the tale and the tempo, as if its `question` alone had been asked.
    `talk.refusal` is asked last, right before the model would be, so nothing above waits for the
    model or for its budget. A refusal leaves the history, the tale and the game as they were.
    What is said again is the text that was heard, in a game the reply with the open question, of a
    tale the last sentences (again.py). It enters no history, moves no tale and keeps the question
    of a tool open. A confirmed volume or tempo is no answer that somebody wants to hear again.
    A tool gives its question up unless the device has played it and the next reply that
    is not one of our phrases answers it. So a command gives it up as well.
    At most one filler per turn, only while no segment of the answer exists
    2.5 s after the upload closed. Its stream has its own role and drains
    before the answer opens. A filler alone never makes a turn `ok`.
    The first segment of the answer withdraws the request of the filler in the
    same step. Without a sound so far the filler is dropped. Otherwise only the
    PCM that has arrived is played. So it cannot fail the turn any more.
    Only model text marks server_first_speakable_segment.
    At most two synthesis requests are open: the segment being read and the
    next one, a filler included. No task or queue here holds PCM, except a
    filler: it is read ahead as a whole, 4 s (192 kB) at most.
    A sentence enters the history when the device has played its last sample.
    This is derived from the reported position, so no cancelled turn has to
    clean up, and the report in a late `cancelled` still counts.

A new conversation has an empty history of its own. `recall` may add what was said before it,
as a part of the prompt with its own title. It never makes the word for hello and bye anything but a hello.

A conversation ends 120 s after the last voice or the end of the last reply,
whichever is later, and with the confirmed drain of a farewell. One that is
cancelled before that ends nothing, and no later cancel undoes the end. The next
greeting or first voice then finds an empty history, and that word is a hello
again. A greeting before that continues the conversation. `talk.conversation`
is a number that grows in the step that ends one: at the greeting, in the
hear() or stop() with the first voice, or at the drain of the farewell, before
its turn_end. A farewell without a sound ends it when its turn_end is made. An
adapter that finds it changed since its last look drops the text of all earlier
turns, and with a farewell also that of its own turn. No timer
raises it, so a socket that is lost while idle still has the old number.
`talk.activity` has the time of the last voice or reply of the present conversation,
and an end leaves the old one unchanged. A reply, a greeting or a filler counts when the
device reports new played samples, also in a late `cancelled`. One without a sound does not.
active() takes the time of a resumed conversation, before the first turn.

Every ending is defined
    No speech in 8 s of upload      listen_close(timeout), turn_end(empty, idle). 15 s in a
                                    game, also in the next line
    Speech without words            turn_end(empty, listen), idle once such uploads
                                    in a row make 8 s, but not after the first one
    Upload 2 s behind the clock     cancel(timeout)
    Upload with missing media       cancel(media_gap)
    Recognizer fails                cancel(timeout)
    Model refuses for 1 s           spoken apology, turn_end(failed, idle)
    Model fails after its start     cancel(timeout)
    Answer without a sound          spoken apology, turn_end(failed, idle)
    Speech refuses for 1 s          canned phrase: turn_end(failed), answer: cancel(timeout)
    Speech fails after its start    cancel(timeout), also a filler before the answer began
    Filler refused                  no filler, or none of its later parts
    Nothing of the reply played     cancel(timeout) 30 s after the upload closed or the
                                    greeting began. Only a position over 0 that the
                                    device reports ends this window, no filler does.
    Player waits 10 s for PCM       cancel(timeout), on the model or the speech, also
                                    with a partial frame in hand
    A reply stream of 10 min        cancel(timeout), also when it only trickles or the
                                    device never drains

So no turn stays open. Until capture ends it follows the clock and the limit of
the endpoint decision. Then the 30 s run until a reply sounds, and from its
start the 10 min. These need no cooperation of a provider or the device.

Cancellation. The fence cancels the coroutine and its children in one step.
None of them awaits anything while it unwinds. Timers are cancelled without a
join and carry no effect past the fence. A Dialogue keeps only the history, the
times of the last reply and voice, the length of the last uploads without words
and the phrase rotation.
"""
