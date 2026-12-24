"""SV-015 interface 1. Import from .ports, .text, .effect, .azure and .tone.

Flow. Feed model text to one text.Segmenter per reply, call finish() at its
end, and speak each Segment in order inside TurnWork:

    async with synthesizer.speak(session, fence, segment) as audio:
        async for part in audio:   # ports.Audio, whole 24 kHz mono S16LE samples
            ...

Pre: a live turn or stream Fence of the given open Session, on its loop. The
caller marks server_first_speakable_segment when it finalizes the first one.
Set filler=True outside the answer, so that its timing leaves the markers alone.

Post: part.sample counts the samples before it, across any network chunking.
Exactly one part has final=True. It carries no PCM and part.sample is then the
total. Without it the segment is incomplete. A total of zero is legal. The
caller must then end the turn as failed (TRN-5).

Inv: pull only. No task or queue holds PCM, so whoever stops pulling stops
the producer. Leaving the context, on any path, ends the request without
waiting for the transport. The turn fence aborts it at once, even while the
caller waits elsewhere. Nothing is returned after the fence. A slot is free
again only after connection loss, which the service joins at its exit.

Entering sends the request and waits for the response headers. The next
segment may be entered while the previous one is still read, at most two at a
time per session. A connection that is still closing refuses nobody, but with
every connection in use the next request waits for it. A refusal raises SpeechError before any I/O and changes
nothing. A later failure means missing words, also in a filler, so it ends the
turn through the session's failure path before any cleanup. The caller then
sees SpeechError or, if it was waiting, the cancellation. Diagnostics are fixed
texts without provider detail, region, voice, key or spoken text.
"""

# text.py, effect.py and language/hu/segments.py contain selected Hungarian segmentation,
# SSML and PCM effect rules of xiaozhi-esp32-server and its fork, ledger records
# tts-segmentation, tts-ssml, tts-robot-effects and their tests, under this notice:
#
# MIT License
#
# Copyright (c) 2025 xinnan-tech
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
