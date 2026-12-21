# PR-016 · services-v1.0-rc3

These rules supplement [Device services](../../docs/PROTOCOL.md#device-services)
and [ENV-1 through ENV-5](../v1/lifecycle.md). Each transition is a durable
commit boundary. Crash tests include both sides of dispatch and publication.

## Effect ledger

1. **E1 Scope.** Pre: resolve household, device and mode from current admission,
   check the resource owner, negotiated capability, method and typed arguments.
   Post: deny missing, demo, foreign or unauthorized scope before lookup.
   Invariant: key by (household, device, mode, operation ID), independent of sid
   and turn. Sim uses separate synthetic state and doubles only.
2. **E2 Reserve.** Pre: first authorized call within deadline. Post: atomically
   reserve the key with canonical validated name, args and ttl_ms before work.
   Invariant: persist throughout the retry window across disconnect and restart.
   Reject changed bodies as invalid even while pending. Reordering keys or
   changing correlation fields cannot create another operation or extend TTL.
3. **E3 Dispatch.** Pre: live unclaimed reservation before its receipt deadline.
   Post: durably claim once before the external handoff. Invariant: at most one
   dispatch per key. A repeat while live returns pending without dispatch.
   Cancellation, expiry or restart before claim settles failed. After claim,
   loss of certainty (including a crash in the handoff gap) settles unknown.
4. **E4 Complete.** Pre: live claimed work with a definitive response or
   ambiguous outcome. Post: persist status and data before answering. Invariant:
   identical retries return that exact outcome. Terminal results never change.
   Fence late callbacks. Never auto-retry unknown. Reconcile via separate
   authoritative readback before any new action.

## Jobs

1. **J1 Assign.** Pre: authenticated matching scope and job ID. Only S can
   publish a new uint32 revision. Post: atomically persist intent, state and
   progress, retire the previous checkpoint and acknowledgement. Invariant:
   revision never decreases or wraps. Foreign access changes nothing.
2. **J2 Report.** Pre: D quotes the current assignment for a BLE checkpoint.
   Post: store the report separately from S intent. Invariant: neither a report
   nor an ack advances the revision. Ignore stale messages. Require readback
   on future device revisions or differing content at the same revision from
   the same sender. An identical duplicate has no further effect.
3. **J3 Acknowledge.** Pre: receiver durably processed that sender's message.
   Post: confirm its exact revision with job_ack. Invariant: preserve assignment,
   checkpoint and ack across restart. A lost ack may be repeated without a
   second write or external effect. Recheck ownership on rediscovery.

## App release

1. **R1 Offer.** Pre: idle with a confirmed compatible app and scoped,
   owner-selected manifest. Post: offered only for matching board, layout,
   image format, bootloader requirement and app/pack/store readers. Invariant:
   at least one bootable compatible app at every step. Never erase NVS or
   change the fallback app or its assets.
2. **R2 Stage.** Pre: offered and in maintenance with recovery available.
   Post: downloading into the inactive slot. Only exact size and SHA-256 with
   compatible metadata permit verified. Invariant: never boot unverified
   bytes. Reset while downloading discards partial progress and returns to
   offered. Reset in idle, offered or verified preserves that state.
3. **R3 Activate.** Pre: verified and quiescent with rollback support.
   Post: atomic selection and first trial boot enter pending-boot. Invariant:
   a reset before confirmation rolls back to the previous confirmed app.
4. **R4 Decide.** Pre: pending-boot. Post: healthy local checks within 30 s
   confirm the candidate, local failure or timeout gives rolled-back.
   Invariant: server failure alone never invalidates local health. Reset
   preserves confirmed and rolled-back outcomes.
