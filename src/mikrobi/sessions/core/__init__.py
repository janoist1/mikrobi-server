"""SV-006 W1 interface 3. Import Session from .session, ports and Fence from .ports.

The adapter owns upgrade, frozen-v1 validation, framing and admission release.
Give Session a committed admission, its AccessControl.is_current, a Socket
and a monotonic Clock (integer us from run origin). Use async with session.open()
once and one reader calling receive(). Call check() on admission changes even
when idle. Replacement fences synchronously and aborts with 1008.
Socket.send checks allowed, writes and calls committed() without yielding.
Commit starts the acknowledgement clock. Ordinary commit and drain share
the full 250 ms from write start. Only successful return marks media sent.

Only the owning loop transitions state. start(number, work, failure_cancel)
requires the next turn and a settled predecessor. It returns a turn Fence.
On an opener await settled(). False means closed or still awaiting wire
settlement. True includes local join. Call start without another await.
TurnWork runs ASR, dialogue, TTS and output, returns an encoded turn_end,
and uses spawn(fence, child) for all concurrent local work. No detached tasks.
The fence cancels TurnWork and each child in the same loop step. They share
one cleanup deadline. An exception from a child or effect that started live
fails its owning turn even if the stream retired during execution.
WorkerAdmission.try_acquire reserves before submission. SV-052 owns blocking
work, deeper teardown and slot recovery. Never block the loop. Allow at most
two nested cancellable cleanup awaits. At 20 ms force cleanup, reserving 20 ms
wake lag and six 10 ms passes for the timer's task, unwind and join. If work is
still unfinished when the timer looks at 30 ms, up to 20 ms late, count timeout
and close 1011. Always retain the fence and mark actual join. Abort writes
expire at 60 ms.
Owner cancellation propagates after join. on_cancel returns a hook or None.
Release it on completion. Dispatch receives the remote 1 s target. Pass
local_deadline_us to WorkerLease.cancel. It is None until this turn aborts.
hook.post_cancel(fence, step) records acknowledged or completed once from
any thread on the original trace only, even after the next turn opens.

Carry the original Fence across every await. Check live(fence) immediately
before effects, including provider dispatch. stream(turn, id) issues a narrower
token until retire(stream) after its last write. Never upgrade a stale token.
post(fence, effect) is thread safe. False means unopened, full or stale.
Queues accept 28 ordinary events plus four controls, at most two health.
All effects are synchronous, small and nonblocking. A fence withdraws pending
effects before cleanup. No overlap with a retiring task, even on failure.

send(socket_fence, text) queues session controls independently of turns.
send_control(fence, text) returns commitment even across close. Withdrawal
returns False. Check live before any dependent action such as cancellation.
Outbound.send queues ordinary controls and media in order. Media needs a
stream token. Priority.FILLER excludes it from answer timing. False means
backpressure or stale. Health uses reserved space and can pass media. Only
the owner submits cancel(fence, frame), peer_cancel(turn, ack) and
acknowledge(turn) for validated controls. Fence first, purge, then queue the
announcement on the reserved path before invoking cancellation hooks. A
crossed acknowledgement follows the request. Never retry a partial write.
A blocked old write forces immediate transport abort. Crossed cancels each
need one acknowledgement. Allow the full 1 s from commit before timeout.

mark(fence, name) stamps actual boundaries, including first packet, PCM,
endpoint, recognition, reply, segment, synthesis and encode. The writer
stamps first media send. retire publishes the last reply drain, excluding
playback. Use sample= only for continuous PCM and last voiced anchors.
Supply applicable names to start for nonstandard paths. Retain session.trace
per attempt. Merge snapshot() with the harness's approved PR-002 metadata.
No payloads or identity in metrics.
"""
