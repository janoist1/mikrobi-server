"""SV-021 interface 1. Import Adapter and Observed from .adapter.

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
    every check of the envelope and the frozen shape. It neither blocks nor raises.
    `finish(message, code)` is the handshake's best-effort fatal error.
    `new_input` makes the decoder and detector of one upload.
Invariants
    Input is taken in lockstep: the next message is read after the turn has seen this one,
    or after its fence. So nothing is accepted behind a close or a cancel.
    A stream, its counts and the end of a turn exist once the socket took the message.
    media_begin is out before the first packet is encoded. turn_end follows the device's
    drained report and our own drain, and only turn_end or a settled cancel lets the next
    turn in. `speaking` follows the reports of the device, not what was sent.
    A control of a fenced turn is counted in `discarded`, and never reaches Streams.
Postconditions
    A gap cancels the turn with media_gap. An upload that overruns the turn's mailbox gets
    `error retry_capture`, then cancel(backpressure). Every other violation of the peer is
    told and closes the socket with its number. Our own decoder fault closes with 1011.
    A cancel is answered once. Its local work stops as SV-006 promises. If a packet is
    then in the hands of a blocked transport, the socket closes with 1011 (FEN-8).
    Only answer text that the device reports as played is remembered, at the grain of a
    segment, also from the position in `cancelled`.
Waits
    A `wake_event` without a greeting waits RESERVE_US for its `listen_open`.
    A gap in the provider's audio ends after PAUSE_US, a backstop above the providers' own
    limits. Both end with cancel(timeout) and one count in `timeouts`.
    Open: `notify` is legal but skipped with turn_end(failed, idle) until SV-039.
"""
