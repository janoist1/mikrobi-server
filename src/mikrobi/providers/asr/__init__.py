"""SV-012 interface 1. Import Recognition from .turn and rank from .phrases.

Inside TurnWork, once per turn:

    heard = Recognition(session, clock, fence, recognizer, rank(scope, sources))
    heard.feed(pcm)                    # clean 16 kHz mono s16, pre-roll first
    heard.hypothesis                   # text, coverage and age for the endpoint
    result = await heard.finish(voiced_us=..., since_reply_us=...)

Pre: a live turn fence and a recognizer made for this turn. Feed on the
session loop. finish belongs to the endpoint decision and is called once.

Post: one Result, or RecognitionError with a fixed code. Every failure closes
the recognizer and fences the turn in the step that detects it, so the caller
adds no cleanup. Overflow beyond 800 ms and a chunk older than 800 ms are loss.
From 500 ms `alarmed` is set and the age enters the trace. Turn work must reach
finish or fail the turn. There is no way to give a recognition up, and the turn
does not end while one is open. Finish noise too, with voiced_us=0.

Windows of the recognizer: 800 ms to start, less the audio that already waits,
so about 300 ms after a pre-roll of 500 ms. 400 ms from the end of the audio to
the final text. 2 s for the whole retry. A missed final falls back to the last
partial, marked as not final. A missed answer without text fails the turn.

One retry: only for an ended stream without words, on 1.5 s of audio with 0.5 s
of voice, at least 2 s after the robot's own output. A failed or silent
recognizer is not retried.

Inv: a phrase set works only in the scope it was ranked for. Text, phrases,
audio and keys never enter a repr, an error, a trace or a log.

Recognizers: ScriptedRecognizer in .double needs nothing. WorkerRecognizer in
.worker runs the Azure SDK of .azure in a contained process. It needs a data
stream to its leased child (LinkedAdmission), which SV-052 does not offer yet.
Its bridge ends at the SDK, whose push stream takes audio in memory. A stalled
service connection therefore shows only when the final text misses its window.
"""
