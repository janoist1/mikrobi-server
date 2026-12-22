"""SV-011 media interface 1. Import from mikrobi.media.codec.opus.

Format(rate, frame_ms, max_payload) fixes one negotiated mono direction.
inspect_packet(payload, fmt) checks layout and total duration without a
decoder or any history change. SV-020 calls it before duplicate and clock
checks. Decoder(fmt).decode(payload) repeats inspection before native decode.
Encoder(fmt).encode(pcm) and decode each consume and return exactly one
complete frame. PCM is immutable native S16 on the little-endian hosts.
Frame padding and valid counts belong to the caller.

One ordered worker owns each encoder or decoder for exactly one stream.
Never share, copy or race calls. Close in finally, including on cancellation.
close() is idempotent and terminal. A failed operation also closes the
handle. No history survives into a new stream. Invalid media raises
ValueError, use after close raises RuntimeError. No payload in diagnostics.
"""
