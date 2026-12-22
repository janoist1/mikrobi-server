"""SV-016 output interface 2. Import OutputStream and Packet from .stream.

Preconditions
    In live Session turn work, after media_begin commits, give one OutputStream
    exclusive use of its playback Fence, the session Clock and negotiated 24 kHz
    Format. Pass pure, synchronous packet and media_end formatters and an
    encoded timeout cancel. SV-020 owns wire framing. SV-021 owns validation
    against committed counts and delivers validated reports via playout with
    the original Fence. Keep the stream live until play returns or cancellation.
    Await play once on a cancellable, owner-managed async iterator of mono
    S16LE bytes. A chunk has at most stream.MAX_CHUNK bytes (0.5 s), a longer one
    fails the turn. The producer owns its current chunk and its resource cleanup.

Invariants
    One encoder history across all chunks. Only a final short frame gets zero
    fill. Packet.sample and play's result exclude padding. Never pull the next
    chunk while a complete frame waits. No parallel media queue behind the
    session writer. Pacing counts transport commits, see .pace. From dry, at
    start or after a provider pause, two packets may go at once. Then one goes
    per frame time, ahead of the device by one late wake. Stalled playback
    consumes a finite window. Local writes and repeat reports cannot extend the
    1 s wait. Protocol v1 has no pre-skip: the device plays the 6.5 ms codec delay
    late and trims as much from the end of the PCM.
    Only the original stream token may report progress. Session owns all
    children, writer purge, transport interruption and the local abort limit.

Postconditions
    Return the valid sample count only after sending media_end and receiving
    drain, including for an empty stream. The caller retires the stream after
    writer drain. Failure propagates to the turn owner. Cancellation discards
    any partial frame and codec history. No restart or late report can emit.
"""
