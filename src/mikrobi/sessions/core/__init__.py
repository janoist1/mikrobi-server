"""SV-006 W1 interface 3. Import Session from .session, ports and Fence from .ports.

The adapter owns upgrade, frozen-v1 validation, framing and admission release.
Give Session a committed admission, its AccessControl.is_current, a Socket
and a monotonic Clock (integer us from run origin). Use async with session.open()
once and one reader calling receive(). Call check() on admission changes even
when idle. Replacement fences synchronously and aborts with 1008.
Socket.send checks allowed, writes and calls committed() without yielding.
Commit settles controls and starts the acknowledgement clock. Drain may
suspend afterwards. Only successful return records a media socket write.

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
work, hard containment and slot recovery. Local cleanup must be cancellable
at every await. Reserve 20 ms of the 100 ms limit for timer lag and joining.
At 80 ms the session closes a stalled socket and interrupts cleanup until
joined. Owner cancellation propagates after join. Work that can suppress
interruptions requires containment. on_cancel returns a hook per provider or
None. Call hook.release() on normal completion. Dispatch receives the remote
1 s target and passes session.local_deadline_us to WorkerLease.cancel.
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
Await send_control(fence, text) for commitment before a dependent action
such as cancelling after retry_capture. Withdrawal returns False.
Outbound.send queues ordinary controls and media in order. Media needs a
stream token. Priority.FILLER excludes it from answer timing. False means
backpressure or stale. Health uses reserved space and can pass media. Only
the owner submits cancel(fence, frame), peer_cancel(turn, ack) and
acknowledge(turn) for validated controls. Fence first, purge, then queue the
announcement on the reserved path before invoking cancellation hooks. A
crossed acknowledgement follows the request. Never retry a partial write.
A blocked old write forces immediate transport abort. Crossed cancels each
need one acknowledgement. Missing acknowledgement ends the session at 1 s.

mark(fence, name) stamps actual boundaries, including first packet, PCM,
endpoint, recognition, reply, segment, synthesis and encode. The writer
stamps first media send. retire publishes the last reply drain, excluding
playback. Use sample= only for continuous PCM and last voiced anchors.
Supply applicable names to start for nonstandard paths. Retain session.trace
per attempt. Merge snapshot() with the harness's approved PR-002 metadata.
No payloads or identity in metrics.
"""
