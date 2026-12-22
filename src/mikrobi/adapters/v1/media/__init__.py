"""SV-020 interface 1. One Streams instance per negotiated socket.

Preconditions
    The owner authenticates sid, validates control shape, sender, turn phase
    and FEN-5 crossing eligibility. Serialize calls on one ordered worker.
    Use receive for D bytes only. Use Header.encode for a prepared S packet
    and commit for S bytes only when taken by the socket. Likewise commit
    opens and media_end in order. Decide stop_upload before queuing its close.
    Recheck the session, turn and stream fence before publishing any result.
Invariants
    Consecutive directional stream IDs, one live stream, one upload decoder,
    at most one packet retained. A pending tail counts once but advances no
    samples until sender end. Silence advances samples only. No clock wraps.
    The upload prefix belongs to the ordinary clock. Never prepend it again.
Postconditions
    Frame.audio and End.audio carry each usable upload sample exactly once.
    End.windows finishes VAD. None means discard. MediaGap fences this turn
    before requesting cancellation. MediaError retires the socket. On local
    cancel call fence(turn), on disconnect close(). Never reuse closed state.
    Only the turn owner may authorize a crossed opener while cancel is pending.
    Report playout against committed bytes, even while the next write waits.
"""
