"""SV-011 media interface 1. Import InputStream from .stream and VADs from .vad.

One ordered worker owns one 16 kHz InputStream per admitted upload. Supply
a factory producing a fresh detector for every stream. SV-020 validates
stream, continuity, pre-roll and negotiated silence before delivery.
Pass each accepted packet once, including history. For a padded final
packet supply valid_samples only after matching sender close. Discard
uncommitted packets on authoritative receiver close. No packet or silence
may follow a trimmed frame.

Audio.pcm goes straight to recognition. Silence carries equivalent timed
zeros. Every accepted sample advances the exclusive position exactly once.
Only the detector sees gained windows. Decisions cover consecutive ranges
[start, end) in samples. Fewer than 512 samples remain between calls.
finish() covers that tail once, zero-filling only the detector input.
gap() reports loss at the current position without inventing media or
flushing the tail. On cancellation close() discards the tail. All three
operations and any processing failure retire the stream and its decoder.
Only close() may repeat. Never forward a result after the session fence.
"""
