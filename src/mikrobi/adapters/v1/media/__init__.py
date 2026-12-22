"""SV-020 interface 2. Import Streams from .streams, Header and the errors from .wire.

One Streams per negotiated socket holds everything the binary channel and the
stream controls agree on: IDs, both sample clocks and the close counts. It knows
no turns, does no I/O and reads no wall clock.

Preconditions
    One owner calls it from one thread, in wire order. The owner has validated
    each control's shape, sid and sender, and has discarded or refused controls
    of a turn that is not active (IDS-1, FEN-5). Controls of the active turn
    then name only their stream here.
    Pass receive() every binary message as it arrives. Frame outgoing packets
    with Header.encode, which is pure. Report commit(), open_playback() and
    end_playback() when the socket takes that message, never when it is queued.
    Call stop_upload() before queuing the listen_close that it authorizes.
    Call fence() whenever a turn retires, by cancel or by turn_end, and close()
    when the session ends. A fence or commit callback of an older turn must be
    stopped by the session fence. Recheck that fence before using a result.
Invariants
    At most one stream is open and it is the newest of its direction.
    The upload clock starts at 0 and includes the pre-roll. Position advances
    only by whole frames, negotiated silence and the valid part of a padded
    frame once its end control matches. No clock wraps.
    Payloads are inspected before they are decoded, and never for a retired
    stream. Each upload has its own decoder and detector.
Postconditions
    None means discarded and counted: a retired stream, a repeat or a late
    local decision. Nothing else changed. After close() everything is discarded.
    Frame.audio and End.audio together carry each usable sample exactly once.
    MediaGap means the turn is fenced here. Cancel it with its reason.
    MediaError means the session is closed here. Close the socket with its
    code and number. Any other exception closes it too and is a local fault,
    including a decoder or detector that fails on an inspected packet.
"""
