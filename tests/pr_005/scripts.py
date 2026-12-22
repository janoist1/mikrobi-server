"""What the harness lets the two sides do: whole turns, stray callbacks and what an action writes."""

from tests.pr_005.model import Message

Action = tuple[str, str, Message]  # (role, action, arguments)
IDENTITY = ("sid", "turn", "stream", "outcome", "following", "role", "kind", "work")
TURN_CALLBACKS: list[tuple[str, Message]] = [
    ("text", {"final": True}),
    *[("reply", {"kind": kind}) for kind in ("answer", "greeting", "notice", "story")],
    *[("begin", {"role": role}) for role in ("answer", "filler", "greeting", "story")],
    ("tool", {"call": "late"}),
    *[("complete", {"outcome": o, "following": "idle"}) for o in ("ok", "empty", "busy")],
    *[("complete", {"outcome": "failed", "following": n}) for n in ("idle", "listen")],
    ("complete", {"outcome": "empty", "following": "sleep"}),
]
STREAM_CALLBACKS: list[tuple[str, str, Message]] = [
    *[("S", "pcm", {"valid": 1, "payload": "late"}), ("S", "cue", {}), ("S", "finish", {})],
    *[("S", "endpoint", {"reason": "timeout"}), ("D", "render", {})],
]

# Whole turns as (role, action, variant), the longest one with a filler and an answer. They bring
# random runs quickly to every phase. Variant 1 of a media action is the padded final frame,
# that of `render` plays without a report.
ANSWER = [
    *[("D", "listen", 0), ("D", "frame", 0), ("D", "frame", 1), ("D", "stop", 0)],
    *[("S", "text", 0), ("S", "reply", 0)],
    *[("S", "begin", 1), ("S", "pcm", 0), ("S", "finish", 0), ("D", "render", 0)],
    *[("S", "begin", 0), ("S", "cue", 0), ("S", "pcm", 0), ("D", "render", 1)],
    *[("S", "pcm", 0), ("D", "render", 0), ("S", "pcm", 1)],
    *[("S", "finish", 0), ("D", "render", 0), ("S", "complete", 0)],
]
SILENT = [*ANSWER[:10], ("S", "begin", 0), ("S", "finish", 0), ("D", "render", 0)]
SURVIVORS = {"cancel", "cancelled", "turn_end"}  # What a fence leaves of the waiting messages.
UPLOAD = {"media", "silence", "listen_close"}
SHORT = [
    *[("S", "reply", 0), ("S", "begin", 0), ("S", "pcm", 0), ("S", "finish", 0)],
    *[("D", "render", 0), ("S", "complete", 0)],
]
TURNS = {
    "answer": ANSWER,
    "silent": [*SILENT, ("S", "complete", 0)],
    "greeting": [("D", "wake", 0), *SHORT],
}
TURNS["notice"] = [("D", "notify", 0), *SHORT]

# How each side opens a stream: the actions before the open, then those that a cancel can cross.
OPENS = {
    "D": ([("D", "wake", 1)], [("D", "listen", 0), ("D", "frame", 0)]),
    "S": ([("D", "wake", 0), ("S", "reply", 0)], [("S", "begin", 0), ("S", "pcm", 0)]),
}

# The one message that a local action writes or queues. `cancel` and `render` depend on the turn.
WRITES = {
    **{"wake": "wake_event", "notify": "notify", "listen": "listen_open", "frame": "media"},
    **{"silence": "silence", "stop": "listen_close", "endpoint": "listen_close"},
    **{"text": "transcript", "reply": "reply_begin", "begin": "media_begin", "pcm": "media"},
    **{"cue": "cue", "finish": "media_end", "complete": "turn_end", "tool": "call"},
    **{"cancel": "cancel", "render": "playout"},
}
