"""SV-013 media interface 1. Import Endpointer and its types from .decide.

One owner drives one Endpointer per admitted upload. It holds no clock,
task or I/O and shares nothing with other uploads. Time is the exclusive
16 kHz sample position of the last VAD window, pre-roll included.

vad(start, end, voiced) takes every InputStream window in order, including
negotiated silence. heard(Heard) takes recognizer results in callback order.
On the device's close call stop(windows) with every window that the close
releases, from the held padded frame and from finish(). Never pass those to
vad(): the server must not add a close of its own. gap() is a detected loss.
Each returns the Endpoint when that input decides the turn, otherwise None.
Fence results of older turns before heard(). The first decision is final:
later input returns None.

Map Reason.SILENCE to listen_close(endpoint), LIMIT to listen_close(timeout)
and GAP to cancel(media_gap), never to an endpoint. STOP answers the device's
own close. Manual mode ends only by STOP, LIMIT or GAP. A stalled upload
produces no decision, so the session keeps its own wall-clock deadline.

Kind describes the words known at the decision. EMPTY then means that no
words arrived yet. Await the recognizer's final result before reporting an
empty turn. Heard carries the text of one recognizer segment. Partials
replace the open segment and a final closes it. Text is NFC. Heard.end is
where its last recognized word ends, never how far audio was fed. Otherwise
revised partials push the speech end into the silence and unheard words count
as covered.

policy.py has all holds in one table, by the words and by the situation of the talk. Give the
Moment that the dialogue names at the start of the upload. Without one it is ordinary talk.
"""
