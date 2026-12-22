"""SV-021 interface 2. Import Adapter and Observed from .adapter.

The turns of one open v1 socket: what a message of the device means here and now,
and how a decision of the dialogue becomes ordered controls and media.

    socket = Observed(owner.guard(transport))       # before the handshake writes to it
    ...  receive(hello), send_ack(socket), owner.bind(session)
    async with session.open():
        adapter = Adapter(socket, session, clock, peer.opened, timers, owner, dialogue,
                          service, finish, new_input)
        await adapter.run()

Preconditions
    `timers` is a TaskGroup outside session.open(). `owner` is SV-022's Owner and `talk`
    keeps the port of SV-017's Dialogue: the adapter starts the turn that it returns.
    `service(control, raw)` gets `capabilities`, `result`, `job` and `job_ack` after
    every check of the envelope, the frozen shape and the refinements of services-v1.0.
    It neither blocks nor raises.
    `finish(message, code)` is the handshake's best-effort fatal error.
    `new_input` makes the decoder and detector of one upload.
Invariants
    Input is taken in lockstep: the next message is read after the turn has seen this one,
    or after its fence. So nothing is accepted behind a close or a cancel.
    A stream, its counts and the end of a turn exist once the socket took the message.
    media_begin is out before the first packet is encoded. turn_end follows the device's
    drained report and our own drain, and only turn_end or a settled cancel lets the next
    turn in. `speaking` follows the reports of the device, not what was sent.
    A `playout`, and a `listen_close` or `silence` after the upload has ended, are judged and
    applied in the step that received them. Other input of the upload waits for the turn's
    mailbox.
    While turn_end waits for the line, the turn is over here and open for the device: its
    messages reach no turn code, but a breach is still fatal.
    A control of a fenced turn is counted in `discarded`, and never reaches Streams.
    Streams are retired with their turn, and closed whenever the transport is aborted.
Postconditions
    A gap cancels the turn with media_gap. An overrun of the turn's mailbox fences it at once
    and sends `error retry_capture` if a capture is lost, then cancel(backpressure). If the
    reserved lane has no room for the first, the socket closes with 1011 instead. Every other
    violation of the peer is told and closes the socket with its number. Our own decoder
    fault closes with 1011.
    A cancel is answered once. Its local work stops as SV-006 promises. If a packet is
    then in the hands of a blocked transport, the socket closes with 1011 (FEN-8).
    Only answer text that the device reports as played is remembered, at the grain of a
    segment, also from the position in `cancelled`. If `talk.conversation` changed in a
    turn, a resume that offers this turn or a later one gets no text of the turns before it.
    A farewell is over with the confirmed drain of its audio. Then such a resume gets none of
    its own turn either, whatever comes later. One that is cancelled before that drops nothing.
    A device that offers a lower turn gets the turns up to that one, as RES-3 says. So the
    change is recorded in the step in which the socket takes the end of the turn.
Waits
    A `wake_event` without a greeting waits RESERVE_US for its `listen_open`.
    SV-017 ends a turn whose player waits 10 s for PCM. PAUSE_US is only a backstop
    behind that limit. RESERVE_US and PAUSE_US end with cancel(timeout) and count one timeout.
    A device that reports nothing gets at most what SV-016 credits it with. The rest and
    media_end stay here, and its 1 s stall limit ends the turn.
    Open: `notify` is legal but skipped with turn_end(failed, idle) until SV-039.
"""
