# Mikrobi v1 lifecycle contract

Contract revision `v1.0-rc1`. These numbered rules are the normative state machines behind [PROTOCOL](../../docs/PROTOCOL.md), which owns message fields and transport. Both the Python server and the C++ firmware implement them. The [reference model](../../tests/pr_005/model.py) executes them and the [vectors](README.md) cite them. A rule ID is permanent. A changed rule needs a new contract revision.

**Terms.** D is the client and S the server. **Pre** is what must hold for the step to be legal, **Post** what it establishes, **Inv** what stays true afterwards. An ID is **live** (open now), **retired** (at or below the opened high-water mark and no longer open) or **future** (above it). **Fatal** is a protocol error handled by ERR-1. **Discard** means count it and do nothing else: no reply, no state change, no effect. A turn is **active** from its opening control until it is fenced or ended, and **settled** when it can no longer cause traffic in either direction (TRN-2).

Both channels are reliable and ordered. They are independent, so a message can always cross one from the other side. Every "crossing" below follows from that alone.

## Admission

Check in the order ADM-1 to ADM-5 and stop at the first failure. Nothing is allocated before the upgrade succeeds.

- **ADM-1 Route and protocol.** Pre: origin, method and path match the listener's allowlist exactly, otherwise 404, which includes another major's path. A query component gives 400. A socket route without a WebSocket upgrade that offers `mikrobi.v1` gives 426. Inv: no redirect and no translation.
- **ADM-2 Device credential.** Pre: the Bearer credential is known, not revoked and inside its validity interval `[from, until)`. Absent, forged, expired and revoked credentials all give 401. During rotation both generations are valid inside their own intervals. Inv: a cookie or a claimed identity is never consulted on a device route.
- **ADM-3 Profile scope.** Pre: the authenticated principal's profile (T25S, sim) is allowed on this listener, otherwise 403.
- **ADM-4 Demo grant.** Pre: the exact `Origin` matches, otherwise 403. `POST /mikrobi/v1/demo/session` returns 204 with a single-use grant after a passed challenge, otherwise 403. The demo socket needs an unused, unexpired grant, otherwise 401. Post: the grant is consumed atomically by this check, even if ADM-5 then refuses. Inv: Authorization is never consulted on a demo route.
- **ADM-5 Ownership and capacity.** Pre: the principal resolves to exactly one enabled device and household, otherwise 409. A principal over its own rate or quota gets 429, a service without a free slot 503, both with `Retry-After`. Post: 101. An older socket of the same principal is ended (SES-3) before the new one reads its hello and is closed with 1008. That close concerns the old socket only and is no denial of the new one.
- **ADM-6 Revocation.** Post: every live socket of the principal closes with `policy`/1008, its turn is fenced and its resume records are deleted.

## Envelope

- **ENV-1 Size.** Text is at most 8,192 bytes, a binary message at most 16 plus the selected `max_payload`. Containers nest at most 8 deep, counting the envelope object as 1. An array has at most 64 entries, a string or member name at most 2,048 UTF-8 bytes after unescaping. A breach is fatal `too_large`/1009.
- **ENV-2 Encoding.** Invalid UTF-8 is fatal `invalid_control`/1007.
- **ENV-3 JSON.** Exactly one object. Duplicate member names at any depth (compared after unescaping), `NaN`, infinities, numbers that overflow a double and escaped lone surrogates are fatal `invalid_control`/1002.
- **ENV-4 Shape.** The type is one its sender may send, `sid` is the session's, every required field is present, and every known field has its type, range and enum value. An integer is digits only: `1.0`, `1e0` and `-0` are not integers. A breach is fatal `invalid_control`/1002. Unknown members of a known type are ignored. `emotion` is an open name, not an enum.
- **ENV-5 Capability.** `silence` needs `silence`, `cue` needs `expressions`, `capabilities`, `call` and `result` need `tools`, `job` and `job_ack` need `jobs`, `notify` needs `schedule` for `departure` and `jobs` for `job_done`. Without the selected capability the type counts as unknown (ENV-4).

## Negotiation

- **NEG-1 Hello first.** D's first message is `hello`, S's first is `hello_ack` or a fatal `error`. Neither is repeated. Any other message before the acknowledgement, including media, is fatal `invalid_control`/1002, as is no hello within 5 s of the upgrade.
- **NEG-2 Version.** `v` is 1, otherwise fatal `unsupported_profile`/1002. S selects the lower of the offered and its own minor.
- **NEG-3 Media.** Per direction S selects the first offered duration that it supports. `max_payload` is the lower of the offer and S's cap. No common duration or an offer outside 512–1,275 is fatal `unsupported_profile`/1002.
- **NEG-4 Capabilities.** S selects, in offer order, the offered names that it implements and authorizes. Unknown names and `overlap` are never selected. If `half_duplex`, `cancel` or `playout` is missing from the result, fatal `unsupported_profile`/1002.
- **NEG-5 Confirmation.** D accepts an acknowledgement only if every selected value was offered, the three mandatory names are selected, `overlap` is not, and `resume_state` is `fresh` unless D offered a resume and `resume` is selected. Otherwise fatal `unsupported_profile`/1002.
- **NEG-6 Board.** `board` equals the admitted profile's board, otherwise fatal `policy`/1008.

## Session

- **SES-1 States.** `closed → negotiating → open → closed`. A session opens for S when it writes `hello_ack` and for D when it accepts it. Inv: one `sid` belongs to one socket and is never used again.
- **SES-2 Goodbye.** Post: the sender sends nothing more and closes with 1000. The receiver ends the session without answering. An active turn ends with it, no `cancel` is needed.
- **SES-3 End.** Goodbye, a fatal error, transport loss, revocation and replacement all end a session. Post: the active turn is fenced (FEN-1), every ID of the `sid` is retired, unsent messages are dropped, and later input or callbacks for that `sid` are discarded. S keeps only the RES-1 record.
- **SES-4 Correlated messages.** `health`, `timing`, `capabilities`, `result`, `job` and `job_ack` are session-level. A `turn` in them only correlates: a retired turn is fine, a future one is fatal, and they never change turn state.

## Identifiers and clocks

- **IDS-1 Turns.** D opens every turn, with IDs 1, 2, 3 and so on. `wake_event`, `notify` or a `listen_open` that follows no reservation opens the turn. Pre: the ID is the high-water mark plus one, otherwise fatal `invalid_control`. `listen_open` may also name the reserved turn (TRN-1) or a retired one (FEN-5). Any other control that names a future turn is fatal. Inv: an ID is never reused in a session, whatever ended the turn.
- **IDS-2 Streams.** Upload streams are 1, 3, 5 and so on, playback streams 2, 4, 6. Pre: an open control carries exactly the next ID of its direction, otherwise fatal `invalid_control`. Inv: at most one stream is live per direction, and it is the newest.
- **IDS-3 Lookup.** Binary or stream control on a live stream is processed and on a retired stream discarded. Zero, a future ID or the wrong parity is fatal, `invalid_media` for binary and `invalid_control` for controls. For media a stream is retired once its end control was sent or accepted. `listen_close` must name the turn's own upload (CLO-4).
- **IDS-4 No wrap.** Turn, stream, packet count and exclusive sample end stay within uint32, so the last usable `seq` is 4,294,967,294. A sender starts a new session before one would overflow. A receiver never expects a wrapped value, so a wrap is an ordinary MED-4 violation.

## Turn order

The phases of an active turn are `reserved → capture → thinking → reply ⇄ playing → draining`. The path from `draining` returns to `reply`.

- **TRN-1 Open.** `wake_event(greeting=false)` reserves the turn (`reserved`) for one `listen_open` with the same ID. `wake_event(greeting=true)` and `notify` open a turn without capture (`thinking`). `listen_open` starts `capture`.
- **TRN-2 Settle first.** D opens turn n+1 only when turn n is settled: it is retired, by `turn_end(n)`, by S's `cancel(n)` or by D's own, and if D sent `cancel(n)` it has received `cancelled(n)`. In a crossing, answering S's cancel alone is therefore not enough. Post: when S reads the open, nothing of turn n is in flight in either direction. S treats an open while a turn is active, or while its own cancel is unanswered, as fatal `invalid_control`. Inv: each side needs to remember only the latest turn. D may keep local capture history while it waits.
- **TRN-3 One capture, one transcript, one reply.** At most one upload per turn. Interim transcripts may arrive in `capture` and `thinking`, one final transcript in `thinking`, both only in a turn with an upload. `reply_begin` occurs once, in `thinking`, and moves to `reply`. Anything else is fatal `invalid_control`.
- **TRN-4 Playback streams.** `media_begin` needs `reply` and moves to `playing`, `media_end` moves to `draining`, and the drained `playout` moves back to `reply`. So S opens the next stream, such as an answer after a filler, only after the previous one has drained. A `cue` belongs to the live stream. D discards one whose sample has already played.
- **TRN-5 End.** `turn_end` needs `thinking` or `reply`: capture is closed and every stream drained. `ok` needs at least one stream with played samples. Empty synthesis ends as `failed`. Post: the turn is retired on both sides. `next` is advice for automatic behavior and opens nothing by itself.

## Media

- **MED-1 Header.** At least 16 bytes, kind 1, flags 0 or 1, reserved 0. Otherwise fatal `invalid_media`/1002.
- **MED-2 Order of checks.** Size (ENV-1), header (MED-1), stream lookup (IDS-3), payload (MED-3), duplicate (MED-5), held padded frame (MED-6), continuity (MED-4). The first failure decides. So a payload on a retired stream is never inspected, and a fence turns even a duplicate or a gap into a plain discard.
- **MED-3 Payload.** 1 to `max_payload` bytes, a well-formed mono Opus packet whose total duration equals the negotiated one. Otherwise fatal `invalid_media`/1002 on the first occurrence. The packet may hold several Opus frames.
- **MED-4 Continuity.** `seq` equals the number of packets accepted on the stream, `sample` equals its current position, and the new packet count and position fit uint32 (IDS-4). Post: both advance. A violation cancels the turn with reason `media_gap` and the session stays open. Inv: missing media is never filled in or read as silence.
- **MED-5 Duplicate.** A packet equal in every byte to the last accepted packet of the live stream is discarded. Any other repeated `seq` is a MED-4 violation.
- **MED-6 Padded final frame.** Flag bit 0 marks a frame with 1 to N−1 valid samples, zero-filled to N. It counts as a packet but does not move the position. The receiver holds its PCM until the end control. Further media (except the MED-5 duplicate) or `silence` on that stream is fatal, as `invalid_media` and `invalid_control` respectively.
- **MED-7 Silence.** `sample` equals the position, otherwise MED-4. `samples` is a whole number of frames, at least one and at most 300 ms, no position below `pre_samples` is skipped and no padded frame is held, otherwise fatal `invalid_control`. Post: the position advances and `seq` does not. It may precede packet 0.
- **MED-8 End counts.** In the end control of the media sender, `packets` equals the packets sent, including a padded one. `samples` equals the position, or with a held frame lies strictly between position and position + N. Post: that prefix of the held frame is committed and the padding dropped. 0/0 is a legal empty stream. A mismatch is fatal `invalid_control`.
- **MED-9 Playout.** `accepted` and `played` never decrease and never exceed the packets and valid samples sent. `drained` needs a received `media_end`, all packets accepted and all valid samples played. A breach is fatal `invalid_control`. After an empty stream D reports drained with `played=0`.

## Closing the upload

- **CLO-1 D closes.** `stop` or `limit`, once, after its last packet and not before the declared `pre_samples` were sent. MED-8 applies.
- **CLO-2 S closes.** `endpoint` or `timeout`, once, only while the upload is live at S. `endpoint` is illegal in `manual` mode. The counts are what S accepted. A held padded frame is excluded from both. Post: D stops capture, sends no close of its own afterwards and adopts these counts. Counts above what D sent are fatal `invalid_control`.
- **CLO-3 Crossing.** When both close, S's counts win on both sides. S discards D's crossed close and all late media. Inv: both sides end with the same boundary and S recognized exactly those samples.
- **CLO-4 Repeats.** In an active turn a second identical close from the same sender is discarded, a different one is fatal `invalid_control`. A close never reopens audio.

## Half duplex

- **HDX-1 Exclusion.** Capture and playback are never open together. S opens playback only after the upload closed (TRN-3, TRN-4). D opens capture only when the speaker is idle and its measured tail has passed, also after a cancel. An overlapping `listen_open` is fatal, through TRN-2 for a new turn and through TRN-3 inside the replying one.

## Fencing and cancellation

- **FEN-1 Fence.** Either side fences the active turn at local detection or on receiving a valid `cancel`. Post, before anything else happens: both streams are retired, queued media and text of the turn are dropped and D mutes. Inv: from then on this side emits and accepts no audio, text, cue or tool effect of that turn. All it may still send for the turn is the `cancel` or `turn_end` that announces its own fence, one `cancelled` (FEN-3) and SES-4 diagnostics. `turn_end` and session end fence in the same way.
- **FEN-2 Cancel.** Pre: the turn is active locally. Post: fenced, then one `cancel`. A side sends at most one `cancel` per turn. `cancel` replaces `turn_end`. A MED-4 violation uses this rule with reason `media_gap`.
- **FEN-3 Acknowledge once.** The first `cancel` for the latest turn is answered with exactly one `cancelled`, also when the receiver had already cancelled or ended that turn. A repeated `cancel` is discarded. If D had accepted a `media_begin` in the turn, it adds `playback_stream` and `played` of the latest one. `cancelled` for an active turn is fatal `invalid_control`. For a retired turn whose cancel is not outstanding it is discarded.
- **FEN-4 Crossing.** If both cancel, both acknowledge and each stops once. If `cancel` crosses `turn_end`, D discards the `turn_end` and S still acknowledges. Inv: with both channels empty neither side has an unanswered cancel and both have the same retired IDs.
- **FEN-5 Late messages.** A turn or stream control for a retired turn is discarded. The exceptions are `cancel` and `cancelled` (FEN-3) and the openers `wake_event` and `notify`, which would reuse the ID (IDS-1). A late `listen_open` or `media_begin` is discarded too, but its stream ID must be the next one (IDS-2) and becomes retired, so that the media behind it is discarded and not taken for a future stream.
- **FEN-6 Late callbacks.** Every provider, timer, decoder and output callback carries the `sid` and turn it was started for. Pre: both are the active ones, otherwise it has no effect. The turn alone is not enough, because turn IDs restart with each session.
- **FEN-7 Deadlines.** Within 100 ms of the fence each side has dropped its queues, stopped the turn work it owns and dispatched every remote cancel request. The fence and dispatch instants are `device_abort_turn_fenced`, `server_abort_turn_fenced` and `server_cancel_dispatch_complete`. Remote completion and worker reclamation (`server_workers_reclaimed`) are background work with a 1 s target and never delay `cancelled`. An external effect that may already have happened stays in the operation ledger for readback and is never repeated blindly.
- **FEN-8 No answer.** If a `cancel` or `cancelled` cannot be written within 100 ms, abort the transport. If `cancelled` does not arrive within 1 s, D reconnects and S closes the socket (SES-3).

## Resume

- **RES-1 Record.** When a session ends, S keeps its principal, its last retired turn and the acknowledged conversation context for 60 s, measured on S's monotonic clock from the end. A turn that was active at the end is not part of it. D keeps the `sid` and its last settled turn (TRN-2), zero if none.
- **RES-2 Offer.** Accept if `resume` is selected, the record exists, the principal is the same, at most 60,000 ms have passed and the offered turn is not above the record's last retired turn. The result is `context`. Every other offer gives `expired`, without a reason, and leaves the record untouched. Without an offer, or with `resume` not selected, the state is `fresh` and an offer is ignored.
- **RES-3 Context.** Post: exactly the turns up to the offered one, plus what that session had itself resumed. S drops anything later, even if S had finished it. Acceptance consumes the record, so an offer works once.
- **RES-4 Nothing else.** The new session has a new `sid`, IDs start at 1, 1 and 2, and no turn is active. Media, speech, transcripts, tool calls and replies of the old session are never sent again.

## Errors

- **ERR-1 Fatal.** Send the `error` with its code if the socket still takes it, then close with the code's number. The close number is normative, the `error` message is best effort. Before the acknowledgement it carries no `sid`. If one message breaks several rules outside MED-2, any of the applicable errors is conforming. The numbers are 1002 for `unsupported_profile`, `invalid_control` and `invalid_media`, 1007 for ENV-2, 1008 for `policy`, 1009 for `too_large` and 1013 for `overload`. Post: the session ended (SES-3).
- **ERR-2 Conforming peers never disagree.** Between two conforming peers no interleaving leads to a fatal error or a `media_gap`. A discard is then always caused by a fence or a close that crossed.
- **ERR-3 Recoverable.** `error(fatal=false)` is information and changes no state. If it names a turn it precedes that turn's `cancel` or `turn_end`, and FEN-5 applies to it.
