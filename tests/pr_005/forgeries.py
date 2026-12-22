"""Messages that a side's peer cannot have sent, given what the socket of that side took."""

from tests.pr_005.model import Message
from tests.pr_005.view import View


def to_device(v: View, plan: View) -> list[Message]:
    """`v` holds what D wrote and accepted, `plan` also what still waits."""
    forged: list[Message] = []
    turn = {"turn": plan.high}
    phase = v.phase if v.turn and v.interrupted != "?" else v.interrupted
    if plan.high > v.high:
        forged.append({"type": "transcript", **turn, "text": "a", "final": False})
    elif plan.turn or "D" in plan.unacknowledged:
        following = {"stream": v.opened["down"] + 2, "role": plan.kind or "answer"}
        if phase not in {"", "?", "reply"}:
            forged.append({"type": "media_begin", **turn, **following})
    if plan.turn == v.turn and plan.upload and v.phase == "capture":
        beyond = max(plan.packets, v.packets + 1)
        counts = {"packets": beyond, "samples": beyond * v.frame["up"]}
        close = {"type": "listen_close", **turn, "stream": plan.upload, "reason": "timeout"}
        forged.append(close | counts)
        forged.append({"type": "reply_begin", **turn, "kind": "answer"})
    return forged


def to_server(v: View, plan: View) -> list[Message]:
    forged: list[Message] = []
    following: Message = {"type": "wake_event", "source": "button", "greeting": True}
    if v.turn or v.unacknowledged:
        forged.append(following | {"turn": v.high + 1})
    if v.phase in {"playing", "draining"} and plan.turn:
        beyond = max(plan.packets, v.packets + 1)
        report = {"type": "playout", "turn": v.turn, "stream": v.opened["down"], "played": 0}
        report |= {"queued_ms": 0, "underruns": v.underruns, "drained": False}
        forged.append(report | {"accepted": beyond, "played": v.played})
        forged.append(report | {"accepted": v.packets, "played": v.position + 1})
    return forged


FORGED = {"D": to_device, "S": to_server}
