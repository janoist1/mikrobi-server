# PR-016 · services-v1.0-rc7

These rules supplement [Device services](../../docs/PROTOCOL.md#device-services)
and [ENV-1 through ENV-5](../v1/lifecycle.md). Each durable transition is a
crash boundary. Use independent monotonic clocks in milliseconds.

## Effect ledger

1. **E1 Scope and class.** Pre: check current admission, household, device,
   mode, capability and typed arguments. Deny missing, demo or foreign scope
   before lookup. Post: each [registered](catalog.json) read executes anew
   without persistence. E2–E6 govern mutations. Invariant: key by authenticated
   (household, device, mode, ID) across sessions. Sim uses separate doubles.
2. **E2 Sender.** Pre: S assigns a never-reused ID and retains first-send time.
   Post: send the same operation again only at elapsed time below 600 s. At
   600 s or on any S restart, settle every unresolved mutation unknown and use
   readback. Never compare monotonic clocks across boots. Invariant: neither
   reconnect nor retry renews that window. Never auto-retry unknown.
3. **E3 Reserve.** Pre: validate name, args and ttl_ms. All numbers anywhere
   in args must be digit-only integers per ENV-4. Compare parsed values by
   type and value, ignoring object order, sid and turn. Post: busy, denied and
   invalid store nothing and permit a later valid reservation. Otherwise
   reserve durably before dispatch. Invariant: reject changed bodies as
   invalid. Identical retries return pending or the exact saved result and
   data. They never renew the original receipt deadline.
4. **E4 Claim.** Pre: live unclaimed reservation before deadline. Post: commit
   the sole dispatch right before handoff. Cancellation before claim settles
   failed. After claim ignore cancellation and await definitive completion or
   deadline. Expiry or D restart settles unclaimed work failed and claimed work
   unknown. Invariant: only ok, accepted, failed and unknown can finish a
   claim. Persist before reply. Ignore late completions and reconcile unknown
   by separate readback.
5. **E5 Retention.** Pre: provisioning a new identity creates an empty
   64-entry ledger. Post: retain each terminal record for at least 900 s of
   accumulated D uptime after completion. Checkpoint elapsed uptime across
   boots at most once per minute, rounded down, only while terminal records
   exist. If no slot can be freed, refuse new mutations as busy. Invariant:
   exclude powered-off time and never evict open or younger records.
6. **E6 Loss.** Pre: after provisioning, a missing or unreadable ledger is a
   loss. Persist an open quarantine independently of the lost ledger.
   Post: return busy for all mutations until 900 s after the later of boot
   and loss detection. Each reboot restarts an open quarantine. At expiry
   create a fresh empty ledger and durably close quarantine. Subsequent
   boots use E5. Invariant: E2 and E5 leave a 300 s delivery margin.
   Dispatch at most once per key assumes each retry reaches D less than
   300 s after S sends it.

## Jobs

1. **J1 Assignment.** Pre: matching scope and job ID. Only S advances durable
   intent. Post: a higher uint32 revision replaces the assignment and retires
   its checkpoint. Silently ignore only lower revisions. D retains its
   assignment without ack on different S content at the same revision.
   Invariant: never wrap.
2. **J2 Progress.** Pre: D quotes the assigned revision. Post: store the
   checkpoint separately. Accept equal or higher progress and allow nonterminal
   states to alternate. Lower progress in the current revision triggers S
   readback without acknowledgement. Invariant: identical reports are
   duplicates. After done, failed or cancelled every other report conflicts,
   even at lower progress. On conflict, lower progress or a future D revision,
   S calls `job.status`. S does the same if its `job` lacks a `job_ack` on
   a live socket at the [catalog](catalog.json) deadline (5 s from send).
   If `job.status` returns S's current revision with identical assignment
   content, S treats its message as acknowledged, preserves the checkpoint
   and publishes nothing. Otherwise take the higher of S's and D's revisions.
   If D does not know the job, use S's revision alone.
   At a maximum of 4294967295 S uses a new job ID. Otherwise S publishes
   the maximum plus one and resumes normal delivery.
3. **J3 Delivery.** Pre: at most one outstanding report per job per direction
   on this socket. Post: replace any waiting checkpoint with the latest,
   send it when the outstanding report is acknowledged. A job_ack confirms
   only that socket's outstanding report at that revision. On reconnect
   discard the old flight and resend the latest durable state. Sending or
   receiving a higher job revision retires older outstanding and waiting
   reports in both directions. Ignore retired acks. Invariant:
   acknowledge every durably accepted report and identical duplicate, never
   stale or conflicting reports. An ack never advances a revision.

## App release

1. **R1 Offer.** Pre: S increases uint32 selection on each owner choice,
   including reselection of a build. D accepts only a selection above its
   persisted last conclusion and no lower than the highest selection seen.
   Persist that high-water mark even across withdrawal, replacement and reboot.
   S can recover D's highest selection from `status`. SV-043 owns the field.
   D checks board, layout, format, bootloader and app/pack/store compatibility.
   Ignore unknown manifest members.
   Post: idle becomes offered, or immediately confirmed for the running
   confirmed digest. Withdrawal or replacement before selected returns to
   idle without concluding. Invariant: confirmed, rolled-back and failed
   persist the selection and outcome before accepting another offer.
2. **R2 Stage.** Pre: offered, in maintenance with recovery available. Post:
   download only to the inactive slot. Exact size, SHA-256 and compatibility
   permit verified. A bad size or digest, timeout, reset during download or
   other artifact failure spends one persisted attempt. Return to offered
   after failures one and two, conclude failed on the third. Invariant:
   withdrawals and reboots cannot replenish a selection's attempts.
3. **R3 Select once.** Pre: verified, quiescent and rollback available.
   Post: persist selected and request the candidate slot once. On boot
   inspect the running app. Only the candidate's first boot in selected
   enters pending-boot. If the previous confirmed app boots in selected or
   pending-boot, persist rolled-back immediately, including when the trial
   died before recording its first boot. Never select that candidate again
   for this selection. Invariant: never boot unverified bytes. At every
   boundary retain a bootable compatible confirmed slot and its assets.
   Never erase NVS.
4. **R4 Decide.** Pre: pending-boot. Post: if local checks pass within 30 s,
   mark the candidate slot valid first, then persist confirmed. A candidate
   that boots in pending-boot with its slot already valid persists confirmed.
   Before the validity mark, local failure, reset or 30 s without local health
   rolls back. Invariant: server failure alone never invalidates local health.
   Reset preserves all other phases except the R2 and R3 cases.

## HTTPS and notifications

1. **H1 Order.** Pre: match method and path on the exact listener. Post: stop
   at the first failure in the [ordered list](README.md#https). Invariant:
   another listener's route gives 404. A foreign demo Origin gives 403.
   After scope and before quota, a device principal without exactly one
   enabled device and household gives 409 (ADM-5). The revision conflict
   check remains last. Count from the first request byte
   after TLS. Asset and artifact have a 10 s receive stall limit and total
   budgets of 30 s and 300 s respectively.
2. **H2 Capture.** Pre: check live unused grant, generation, scope, ID and
   purpose. Post: consume atomically after all header checks and before
   receiving any body. Earlier rejection leaves it usable until expiry.
   Invariant: no later failure restores it. D never repeats an upload on the
   same grant. Definite errors settle failed and lost responses unknown.
3. **N1 Notify.** Pre: validate job_done args.id or departure args.stop and
   args.route, scope, quiet hours and expiry. Post: S retains each ref per
   device for at least 24 h. Skip repeats without a second effect or spoken
   reply. Invariant: D repeats only an unfinished turn's request, at most once
   per reconnect with a newly allocated turn.
