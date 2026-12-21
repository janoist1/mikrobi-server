# Phase 1 migration and acceptance

**Target** — the current T25S runs independent firmware and the Pi 5 runs the independent HA add-on for daily household use. Both application slots hold recoverable Mikrobi builds. All required [parity checks](#parity-checklist) and both [firmware](../../mikrobi-firmware/docs/SCORECARD.md) and [server/end-to-end](SCORECARD.md) scorecards pass. This is a future operator plan. No live state or hardware has been verified by writing these documents.

## Order and controls

Keep the original production service, route and household writer intact until the pre-cutover gates pass. Build only [Mikrobi v1](PROTOCOL.md). Never connect a legacy client to the new service or point new firmware at the old one. Compare complete pairs. These comparisons cannot attribute a change to the server or device alone. Use controlled single-variable trials within the candidate for that.

| Pair | Purpose | Return path |
|---|---|---|
| A · original firmware + pinned legacy add-on | Production, physical M0 reference and full rescue | Preserve archived binary, matching add-on, routing, assets, provisioning and compatible data |
| SIM · host-native robot + isolated v1 service | First Hungarian conversation, CI, conformance, load and isolation | Stop simulated clients, withdraw staging and discard synthetic state |
| C · T25S Mikrobi firmware + matching v1 add-on | Temporary qualification, then approved production cutover with two Mikrobi slots | During early trials return to the still-valid A slot. After cutover restore A by re-flashing the archive and restarting its add-on. |

**One robot.** Agree the outage and return deadline for each [reservation](SCHEDULE.md#robot-reservations). Use isolated endpoints and test state. Keep production traffic, settings and service configuration unchanged. Verify A between trials. After both slots have held Mikrobi, restore A from the archive and verify it against the original service. Recreate C only from pinned artifacts. If continuous availability is mandatory, defer trials or arrange another matching board. The installed T25S still needs its own release evidence.

## Flash gate

Before reserving the robot and again before each flash, the owner and sole operator must confirm **all four** conditions.

1. State what only this T25S can answer. Rule out host tests, the sim robot, target cross-builds, linker-map and stack analysis, QEMU and approved recorded evidence for each question. Move everything else to the Mac.
2. Require green offline gates for the exact revisions, profiles, artifacts and scenarios in the batch, including both applicable CI suites, target budgets, emulated boot and a synthetic dry run of the session and its undo. Missing evidence blocks entry.
3. Approve a written batch of questions, expected values, denominators, stop conditions, time limit and return checks. List each required flash and its purpose, including rescue. Reuse an installed verified image when safe. Identify target, prior state, operator and tested rescue path. Require explicit owner authority per live action, including each write, boot selection, effect, spend, service and route change. Clear the complete rescue path before starting.
4. Use **one scripted command** per session. FW-010 runs preflight, flashes only approved prebuilt images where needed, runs the batch, captures allowlisted measurements, evaluates and restores. Never combine build and flash. Pause for supervised steps and verify [write preflight](#firmware) each time. Restore A after B1–B4. For B5–B6 retain the approved pair on success, invoke the agreed recovery on failure.

Only bounded, preapproved runs such as negatives, safe churn and soak may be unattended. Require a watchdog, timeouts, safe stop and owner alert. Keep flashing, updates, boot choices, fault injection, provisioning, effects and rescue supervised. On failure, unexpected state, missing evidence or deadline, stop the batch, isolate and execute the approved undo. Escalate failed recovery immediately. **Reproduce and fix failures offline** with a regression case before the next session. Repeat the gate and obtain fresh approval. No interactive flash/debug loop.

Never edit legacy checkouts, hot-patch production, launch a browser, expose ingress, copy credentials, dump flash or export household data. Use owner-controlled runtime access and synthetic fixtures with effects disabled except for approved supervised cases.

## Measurement contract

### Evidence and cohorts

The verified assessment is mirrored at `docs/OWN_STACK_ASSESSMENT.md` in the legacy workspace. It inspected the client at `009edb58` with local changes and the deployed-server reference at `d1aba69b`. Those are source anchors. FW-001 and SV-002 identify A. PR-020 freezes the W2 M0 snapshot and missing cohorts before the probe. PR-003 verifies unchanged A and completes matched evidence at the start of B2, before candidate comparisons. Earlier Pi 4 observations do not set Pi 5 limits.

| Historical observation | How to use it |
|---|---|
| 20 complete resumes, listen → first ordinary write median 801 ms, p95 854 ms | Reproduce the earcon and tail effect. Do not label this wake latency. |
| Only two ordinary wake uploads observed at 538 and 950 ms | Insufficient to estimate wake percentiles. Collect fresh wakes. |
| Same resumes, TTS start → first accepted download median 2,054 ms | Legacy start precedes model work. Split recognition, model, synthesis and delivery. |
| Legacy post-fix summary, **77 KB free internal at idle and 15.5 KB minimum during conversation + bag BLE** | This is the comparison anchor from the reliability and performance section of the [legacy summary](../../docs/OSSZEFOGLALO.md). Re-run the same states on A. |
| Later serial capture around 48596–48880, ~58 KB free during active WSS, 10.4 KB minimum in a BLE upload window | Possible regression. The minimum may be lifetime-scoped. Reproduce separately with the firmware revision and a scenario-local minimum. The assessment also records a separate 65,835 B long-idle snapshot and 9,216 B largest DMA in a BLE snapshot. Keep each state and era separate. |
| ~7.6 s estimated legacy wake readiness, earlier microphone enable at 7.608 s | Establish reset-to-model-ready and real offline wake acceptance. |
| Owner estimate ~2.0–2.5 s speech end → audible answer | Freeze an acoustic A baseline. The measured 2,054 ms proxy above uses different boundaries. |

PR-001 defines an allowlisted record with run and fixture aliases, revision, build profile, board type, slot role, model manifest revision, provider class, power mode, signal-quality band, link cohort, origin, ordinal, local offsets, sample ranges, outcome and counters. No audio, permanent identifiers, addresses, headers, raw console, household settings or content. PR-002 joins on ephemeral session, turn, stream, sequence and sample. For legacy trials, use one client. Match by run and turn order, reject ambiguous matches and report unpaired counts. Log neither credentials nor the identity mapping.

Use the same board, speaker and mic placement, approved Hungarian stimuli, input level, output volume, power, display, radio conditions, firmware profile where applicable, gateway model, warm state and load. Run paired blocks in alternating order where practical. PR-001 freezes corpus revision and thresholds in W0 before seeing candidate results. Use the same frozen inputs on A and C. Change one variable per comparison. Use the same independent recorder clock for reference speech and robot output, detect acoustic onset and tail, hand-check a sample and reduce to offsets privately. No new board hardware. If acoustic reference is unavailable, report the gap and leave that gate open.

- **M0 without flashing.** Prefer existing approved numeric evidence and owner-approved passive capture during normal use only when identity, consent, inputs, clocks, conditions and denominators meet this contract. No production instrumentation or private media export. Ordinary traffic rarely supplies controlled resets, fixed negatives or same-clock acoustic blocks. Run only the remaining A cohorts in B2. Preserve the snapshot and append results against the locked gaps. Identity or condition drift invalidates the match. Missing required evidence blocks comparison.
- **Voice.** For M0 and applicable release comparisons, run ≥20 automatic warm short non-tool replies per block, two matched blocks for selection and release, ≥20 ordinary wake attempts per phrase, ≥20 automatic resumes and ≥20 cold opens. Separate ready socket with clean media, full handshake, accepted resumption, offered/rejected or unknown, marginal signal, empty speech, button/manual, greeting, filler, tool, story and notification. If legacy lacks warm sockets, compare the ordinary user path as experienced and report the new warm result separately. No fabricated like-for-like baseline.
- **Quality.** Use ≥20 additional labeled hesitation and named-entity cases, on/off confusions, quiet and near/far speech and a fixed ≥1 h negative playback set including TV, near misses and robot output. Compare phrase misses, false wakes/hour, command correctness, empty recognition, echo and clipped or split utterances. Check at least ten physical cancels and one reconnect per route.
- **Boot and resources.** Measure ten resets each on known network and with service unreachable, plus slow network samples. Record idle and active 1 s and 5 s CPU windows, memory before/peak/after, camera, BLE, QR, reconnect and flash quiescence. Repeat the safe mixed churn for 100 cycles at baseline and release. For the BLE gate, wake during a real bag transfer, track live link/transfer through checkpoint, then verify resource readback and cleanup. Record scenario-local allocator minimum and largest block at relevant allocation/free transitions to capture transients, and sample stable states. A prohibited overlap must be refused and counted. Never force unsafe work to complete a test.
- **Statistics.** Count every attempt, failure, timeout, empty reply, clipped prefix, drop and excluded endpoint. For observed durations use median (average middle pair), nearest-rank p95 and p99 (ceil of fraction times valid count), and maximum. Publish valid/total and failed counts alongside. Small-sample tails are descriptive. Repeat a comparison block if a gain is within run-to-run spread. Never discard failed turns to pass a gate.
- **Evidence per milestone.** Keep a numeric run summary under that gate's evidence path with revision, affected cohort, baseline, candidate, delta, outcome and rollback result. Keep host, emulation and B1 evidence separate. Compare the applicable M0 cohorts in W5. Re-run the full release matrix in W6 and release-critical cohorts in W7. Retain the unmodified baseline. Diagnostic and release builds have separate rows.

### Clock boundaries

| Owner | Required observations |
|---|---|
| Device | Reset, app entry, first visible flush, codec, clean PCM, wake readiness, association complete and hello. Per `LATENCY` turn record origin, detector, feedback, listen, playback drain, clean eligibility, VAD, pre-roll origin, first encode-ready and ordinary successful write (`up1`), accepted packet (`down1`), decode, submit (`pcm1`), TX progress, queue age, gaps, abort and drops. |
| Device resources | `mem` free, minimum and largest block for internal, internal DMA and PSRAM. `mem full` task stack location and minimum headroom. New diagnostic `cpu` uses paired runtime snapshots and independent monotonic wall time. Match tasks across creation, deletion and wrap. Percent of one core = 100 × task delta / elapsed. Estimate per-core busy from each idle task. Trace migrations and interrupts separately. Print after capture. |
| Server | Upgrade and hello, packet receive, first usable PCM, last voiced sample and endpoint decision, ASR final, speaker wait, dispatch, first model text, first speakable segment, synthesis request, first PCM, first Opus, actual socket write, drain/cancel, queue ages, loop lag, active workers and RSS. |
| Independent clock | Physical wake phrase completion, last voiced sample of user input, final speaker tail, first audible answer excluding filler/cues and first usable resumed speech. Measure visual timing by panel observation correlated to reset/flush. |

Use monotonic offsets within each host. Do not subtract unrelated clocks. A socket write return is local, `pcm1` precedes codec output and a TLS ticket offer is inconclusive. Require an accepted-session indication. For uncertain link timing, show adjacent local spans and round trip separately. Never substitute manual endpoint runs for automatic turns.

### Release gates

Use the [server scorecard](SCORECARD.md) and [device scorecard](../../mikrobi-firmware/docs/SCORECARD.md). The summary below identifies shared operational holds. W3–W4 Mac development is independent of the W2 probe. Only device evidence closes physical rows. W6 requires every pre-cutover row on the exact release pair, including parity, both CI suites and timed undo. W7 adds real daily traffic and final acceptance. Requalify all affected rows when the release changes. Where a historical number has a different boundary, record that limitation and capture the matched M0 observation. An unavailable required observation leaves its gate open. Owner changes require written justification and keep the original targets visible.

| Gate | Decision rule on the final feature-complete build |
|---|---|
| Local response | At an awake display, detector → visible cue median ≤50 ms. With a ready socket and eligible media, detector → successful ordinary write median ≤100 ms and p95 <200 ms. Automatic listening resume marker → first ordinary upload median ≤100 ms with no worse p95 or extra onset loss vs A. Last speaker output → usable clean capture median ≤100 ms is a separate interval. |
| Audible reply | Automatic warm short non-tool turns achieve speech end → first audible answer median ≤1.5 s and nearest-rank p95 ≤2.5 s on two matched blocks with zero unplanned failures in those tests. Keep tool, cold, greeting, filler and resume origins separately labeled. Local heard-you cue is measured independently and excluded from answer timing. |
| Internal headroom | Connected idle ≥95 KiB free internal, mixed conversation + real bag BLE low-water ≥40 KiB and largest internal DMA ≥32 KiB at idle and throughout that required mixed scenario. Measure once permanent pools are allocated and report exact bytes. Keep nesting of allocation classes explicit. |
| Boot | All ten resets in each known-network and service-unreachable controlled cohort show useful visual feedback by 1.0 s and both models are ready by 2.5 s. Verify successful offline detection across both phrases and ≥25% faster matched local-ready median vs A. Report cloud-ready and first turn separately. |
| Robustness and quality | Zero unexplained resets, lost nominal capture blocks, unexplained underruns or stale audio. Classify deliberate pauses and cancel drops. No increase in false or missed wakes, clipped onsets, premature splits or incorrect household actions on the matched set. |
| Abort, load and CI | Device and server stop local turn work within 100 ms of local receipt or detection. Keep remote dispatch, provider acknowledgement and physical effect readback separate. N=4 connected robots, two simultaneously active from different households and one demo qualify on the Pi. Require both CI suites and all timing/queue checks in the scorecards. |
| Recovery | Pass offline validation, interrupted updates, both slot directions, native pair return and full fork rescue. Restore one writer, no duplicate effects, usable prior assets and settings, consistent data and an actual known-good turn within 30 min per rehearsed return path. |

The most promising early client win is removing the automatic resume earcon and long fixed gate. The assessment's illustrative ordinary warm speech budget was 1.81 s. Model response and TTS commonly dominate the adjustable reply path. PR-019 selects a model and checks endpointing, segmentation and pooled synthesis on the frozen Hungarian cohort at agreed cost and quality. PR-022 repeats the selected profile on the release pair. A fast local cue acknowledges hearing independently of answer latency. Hold promotion if the acoustic gate fails.

## Runbook

For each wave record the route class, writer, build revisions, last compatible pair and numeric exit report. Use [the joint schedule](SCHEDULE.md) to reserve the operator and apply the [flash gate](#flash-gate). Approve live actions individually. A plan, slot reservation or successful dry run never grants rollout authority.

### W0 and W1 · Prove conversation off the robot

1. PR-001 freezes scoring, thresholds, synthetic cohorts, HA limits and missing-data rules. PR-005 and PR-016 publish v1 fixtures. The two host builds exercise portable drivers and protocol refusals. Require clean, deterministic CI including golden audio and cross-language replay.
2. Run SV-063 and PR-017 locally, then SV-064 with four headless robots and two active households. PR-023 requires a live host mic, an intelligible Hungarian answer, follow-up, manual stop and cancel with explicitly approved, budgeted providers. Use generated fixtures for unattended tests. Close the trial and check no pending work.
3. **Undo** by stopping the sim clients and private test service. No A route, board or data changes are involved.

### W2 · Build, freeze available M0 evidence and probe once

1. Review A manifests, layout, archived binary, readers and rescue access with the owner. FW-044 classifies existing kernel evidence. PR-020 freezes the admissible baseline and gaps without a device session. Keep the two historical heap observations separate.
2. After PR-023 build both ESP-IDF profiles on the Mac. Run FW-065 boot and synthetic flash faults, size, map, stack and source checks from the first build. Package both models, validate migration and rehearse app-only preflight and return. PR-024 separately uses a sim client for isolated Pi ingress and route denial. Drain and withdraw staging, verify HA health and the original writer.
3. **B1** runs FW-069 immediately after the first integrated build qualifies offline. Confirm actual layout, rollback support, archive and local recovery before an owner-supervised inactive-slot install. Check only simultaneous TLS, Opus, wake and eyes memory/DMA, both cores and continuous duplex I2S/codec service against the [probe card](../../mikrobi-firmware/docs/TASKS.md#fw-069--probe-concurrent-load-once). Use an isolated peer and disable persistent migration. **Undo** by supervised local return to A, confirming settings and an ordinary turn. Never rely on unproved automatic fallback. B1 closes no device row.

### W3 and W4 · Finish features on the Mac

1. W3 runs household journeys and 100 interleaved turns with synthetic scopes, timed playout, fake HA, controls, battery and tuning. W4 adds camera, QR, BLE, job and transit success and failure cases with HAL doubles or approved numeric replay. Exercise the demo through headless HTTP/WSS clients. No public activation.
2. Test resource contention, migration in both directions, rollback, OTA and pack interruptions. Pass the N=4 load model and ARM64 package. Rehearse all scripts and pin variants. PR-018 separately proves isolated Supervisor restart and route reversal on the Pi with the sim robot. **Undo** by draining and removing staging and discarding test state. Keep A in production.

### W5 · Qualify the feature-complete candidate

1. **B2** starts read-only on A. PR-003 completes the controlled M0 gaps, verifies collector overhead and confirms an ordinary turn. Only then install C under [slot preflight](#slot-and-data-recovery) and verify any B1 corrections first. FW-016 and FW-057 prove failed pending boot back to A, both wake phrases, eyes, DMA service, cold boot, actual kernel dispatch, CPU and negatives.
2. Under separate approval reopen private staging. FW-047 checks saved network, identity and interrupted settings. FW-023 joins C. FW-051 compares TLS profiles. PR-019 selects model, endpoint, segmentation and cue with two acoustic blocks. PR-008 compares 20/60 ms media, wake, resume, buttons, jitter, reconnect, failed provider and stale generation. **Undo** by fencing work, selecting A and verifying settings and a turn.
3. **B3** runs FW-029 and PR-009 with the real panel, controls, memory, CPU, timing, tuning, battery, admin, story, supervised enrollment/forget and one approved reversible HA effect on an isolated target. FW-052 and PR-010 confirm camera, QR, BLE handoffs, cloud restart, readback, transit expiry and demo contention. Require success and failure cases. **Undo** by closing admission and jobs, revoking grants, expiring schedules, reconciling effects by readback, restoring settings and verifying A. Never repeat an uncertain effect.

### W6 · Qualify the exact release and both recovery paths

1. **B4** verifies W4 synthetic data checks and the pinned ARM64 candidate, routes, app images, readers and manifests. PR-025 proves the archived legacy binary can restore A while preserving a confirmed native app. Only then may FW-040 temporarily replace the final legacy slot. Prove both native directions and interrupted OTA/pack recovery in FW-053. Run 100-cycle churn and select the power profile in FW-041/FW-042.
2. PR-011 uses the PR-018 staging proof to qualify the Pi with one T25S plus three headless robots, two active turns across two households and a separate demo. PR-027 repeats device and feature parity on the final pair. PR-022 repeats acoustic blocks and blocked-stage aborts. Repeat prior cohorts if build or conditions changed.
3. PR-012 rehearses cutover and recovery on staged data, isolated routes and an isolated copy of the archived add-on. Time a previous-native return and a complete [legacy return](#full-legacy-rollback) separately, each ≤30 min including a known-good turn. **Undo** the rehearsal, verify A on the original production service and leave it in charge. Production routes, add-on and writer have not changed.
4. Both scorecards must have passing release evidence for every pre-cutover row. Confirm all parity journeys, artifact retention, reader compatibility, emergency operator, maintenance window and owner-selected observation rule. Only the daily-use row and its final audits may remain open.

### W7 · Switch the complete pair and accept daily use

1. **B5** under PR-013 needs fresh owner authorization for the exact artifacts, writes, boot selections, service stop/start, routing, household data transition and recovery. Pause admissions, freeze mutations, drain and reconcile jobs, establish a recovery point and high-water cursor. Verify staged deltas and deletion markers. Keep both services fenced during the handover.
2. Flash the qualified Mikrobi builds into **both OTA slots**. With the board in maintenance, write only the inactive app, verify, boot and confirm it locally before touching the other slot. Repeat for the second build. Verify the selected release, a valid previous Mikrobi build, compatible assets, provisioning and settings. Do not depend on a resident legacy slot.
3. Stop the legacy add-on under the approved procedure. Switch the production bundle to the pinned v1 service, verify private ingress and the single writer, then admit the matching robot. Check an ordinary wake, reply, follow-up, admin and one authorized household journey. Start PR-026 only after these checks. On failure freeze mutations and use [full legacy rollback](#full-legacy-rollback).
4. After the observation, **B6** joins FW-043 and SV-048 to audit the device and service. PR-014 repeats release-critical measurements and verifies every parity row, both scorecards, the final native turn, private admin, demo isolation and the restore inventory. Record explicit owner sign-off or restore the last verified pair. Retain all rescue artifacts for the agreed period.

### Daily use rule

**Owner choice before PR-013.** Default to seven days. The shorter proposal requires **72 consecutive hours and ≥50 completed real turns**, with ≥10 turns in each of at least three distinct 24-hour periods measured from the PR-026 start marker after cutover checks. Include two overnight idle/reconnect transitions, both wake phrases, follow-up, story, an approved home interaction and normal daily interruptions. Count all failures separately. Synthetic, scripted and bench turns do not count.

The shorter option is justified only after 100-cycle churn, interrupted updates, measured negatives, matched speech blocks and timed recovery pass on the release pair. Three days keep the original turn count and sample repeated overnight recovery, charging, quiet hours and daily state rollover. This gives less evidence of rare faults and weekday variation. Keep the prior **seven consecutive days and ≥50 real turns across ≥5 days** unless the owner explicitly selects the shorter window. Extend either window until traffic and journeys qualify. An unexplained reset, rollback or material fix restarts the clean window after requalification. Safety, privacy or state-loss failures trigger immediate isolation and recovery.

## Slot and data recovery

### Firmware

1. **Preflight every write.** Verify adequate power, physical recovery access, actual running and inactive app subtypes, valid prior own image, layout, bootloader rollback support, known-good owner-held rescue artifact and local boot selection procedure. Historical notes place the fork in `ota_1` and stock in `ota_0`. Read current state. Never hard-code this order, write the running app, erase shared storage or depend on stock.
2. **First pilot (B1).** Use the verified inactive slot only when the running legacy image and its archived binary are recoverable. Preserve the two 4 MiB app slots, model and asset regions, partition table and bootloader. Use an owner-supervised app-only installation through the verified local path. Require established rollback support before writing. Prove actual failed-health fallback under supervision in B2 before relying on it.
3. **Before boot.** Stage only an exact board-compatible app ≤3.5 MiB including packaging. Validate declared length, digest, image format and compatibility before switching. Quiesce voice, jobs and flash-sensitive tasks. Never publish a partial update. The candidate must start with built-in essentials while legacy assets remain immutable.
4. **Pending boot.** Observe new → pending verification → valid on healthy local checks within 30 s. On failing health, mark invalid and roll back. Test watchdog/reset before confirmation and observe bootloader fallback. Check actual app, settings, asset mapping, audio progress, controls and wake after every fault. An already confirmed but regressed build needs deliberate selection of the previous valid image. Verify it by booting and running a turn.
5. **Second Mikrobi slot.** Only for an authorized W6 rehearsal after PR-025 or for W7 cutover, confirm the first independent image and retain the previous service release and owner-held legacy recovery package. Stage a second known release in the other slot. Prove both directions. Keep persistent schema backward-readable and versioned by reader. Never couple app validity to server reachability.
6. **Pack transition.** Keep shared legacy packs frozen through any required fork return path. Use two ≤3 MiB banks in the existing 6.875 MiB region only if a verified free extent, both readers and the rescue path permit. Stage, verify and publish a redundant per-app reference last. Keep the prior reader's bank until it is no longer needed. Inject interruption before and after the publish. If no safe space exists, retain frozen packs and embedded resources. Do not repartition to force the trial.
7. **Native update undo.** For a failed subsequent Mikrobi update, select the last confirmed compatible Mikrobi app, reader and prior service release, reconcile data, then verify an ordinary turn. This test is separate from rollback of the initial replacement. If the replacement fails during daily acceptance, restore the original pair using the full legacy procedure.

### Full legacy rollback

Start timing at the decision to pause. PR-012 rehearses these steps with isolated services. A real rollback uses the owner-approved production recovery procedure.

1. Fence new admissions, stop the v1 writer and workers, preserve the high-water cursor, reconcile post-switch deltas, deletions, jobs and physical effects locally. Keep both stores intact until counts and readback agree.
2. Identify the last valid app and inactive slot. Verify the archived legacy binary, layout, bootloader, resource set and prior settings reader. Re-flash the archived binary into the inactive slot with app-only preflight, preserving the valid Mikrobi app. Verify bytes, select and boot under supervision. Confirm local boot, original provisioning and settings without exporting them. Verify service-dependent readiness only after the matching add-on restarts.
3. Restore the matching legacy add-on release, compatible local state and previous route bundle, including any legacy discovery cache. Restart the legacy add-on with admissions fenced until the prior writer is safe. Confirm the new service has no write access. Open only the restored legacy pair.
4. Check wake, ordinary spoken answer, private admin, state totals, prior deletions and job readback. Require a single writer, zero duplicate effects and a successful turn within 30 min. Record failure and keep mutations disabled if reconciliation, recovery or the time gate fails. A route change alone cannot restore the firmware.

### NVS, Wi-Fi and device identity

1. FW-046 inventories the legacy schema by names and types, using synthetic data for all fixtures. Check Wi-Fi storage ownership, namespace compatibility and free capacity before any write. Read supported settings in place on the device and atomically stage a separate Mikrobi namespace with a version and completion marker. Preserve legacy Wi-Fi storage and the fork reader. A shared record the old reader cannot use blocks promotion. Do not recover from an NVS init error by erasing storage.
2. Keep the native credential in an owner-provisioned runtime/device store. SV-061 requires a distinct owner-injected native credential. Retain the original credential only for the legacy pair. Never copy credentials or raw NVS between reports, tools, images or builds. Keep HTTPS and WSS scoped to the same device identity and revoke abandoned candidate grants.
3. In B2 before native speech qualification, demonstrate saved-network join, native auth, rejected/revoked credential, interrupted app-record promotion and successful fork rollback using FW-047. If Wi-Fi format or identity is incompatible, use owner-supported re-enrollment and verify the prior network and fork credential remain recoverable. PR-010 verifies FW-031 offline QR recovery on the actual device in B3. Preserve restorable audio, UI and transit preferences via versioned readers. Before canary, map each mutable setting to compatible rollback readback/apply controls. Freeze settings changes for any field with no safe reverse path until that path is qualified. During undo use the old reader's supported controls to restore approved changes and verify local readback.

### Layout or bootloader exception

FW-045 rehearses the application-only path offline. Its live preflight compares installed geometry, OTA state and recovery access before every write. Under the compatible path keep installed NVS, PHY, bootloader, partition table, model and assets intact and verify app-image write bounds from the installed table. Prefer an existing verified updater. If needed, use the reviewed local app-only writer and a separate, owner-approved boot selection. Validate the first pending boot on actual hardware. An app-only write that does not exercise confirmed rollback is insufficient for release.

If geometry is incompatible, bootloader rollback is unavailable or resources cannot fit safely, hold the write gate. Document the smallest compatible change, old/new ranges, state and reader impact, power-loss behavior and how the previous layout and image will be restored under approved local access. Verify a no-credential recovery artifact and a synthetic off-device drill before requesting a dedicated owner decision and operation. Any private recovery material stays on-device or within the owner's established recovery mechanism and out of diagnostics. Retry the untouched layout with embedded/reduced assets where possible. Do not erase or repartition merely to fit the pilot.

### Service and data

- **Before switching** identify the active writer, schema and recovery point. Pin the Supervisor slug, image digests, prior and candidate tunnel bundles, routes, origin targets and discovery cache behavior. Keep the prior origin available but read-only or dormant during candidate ownership. Run aggregate dry checks for text history and archives, family and digest, voice profiles and archive references, device preferences, quotas, job revisions, tombstones and pending effects. Keep private state in authorized local storage. Credentials and private settings remain owner-managed and are never exported to repositories or test reports.
- **At the boundary** cease new work, drain or explicitly cancel, fence old worker epochs and freeze mutations. Record a high-water cursor. Reconcile pre-existing jobs against the actual external state. Verify counts, scope, reader compatibility and available space. Activate one writer and then admit the matching client. Never dual-write HA, bag or voice state.
- **On rollback** stop candidate admissions, reconcile committed deltas and deletion markers since the cursor into a compatible local store under the operator's control. Verify scoped counts and actual HA/bag effects before reactivating the previous writer. If lossless reversal fails, preserve both states, keep mutations off and serve only verified read-only functions until reconciled. A stale snapshot alone is insufficient.
- **Stop immediately** for unauthorized scope, private exposure, duplicate action, unrecoverable state, unexpected reset, boot loop, corruption or lost provisioning. Disable affected operations, isolate the candidate and execute the relevant undo. Hold promotion for timing, quality or resource failures. Re-run the failing cohort after correction. Each return drill must reach an ordinary known-good turn within 30 minutes of the pause.

## Parity checklist

Every box starts open. The operator records the passing build pair, scenario, count, failure cases and rollback result under PR-009, PR-010, PR-027, PR-012 and PR-014. A missing required behavior blocks replacement. Confirm household priorities before freezing M0. Do not equate implementation in an old branch with use on the deployed robot.

| Check | Owner tasks | Observable pass, including failure handling |
|---|---|---|
| ☐ Voice and conversation | SV-011–SV-018, FW-020–FW-023 | Hungarian persona, optional short greeting, button, follow-up, silence, retry, sleep and exit work. No clipped first/last word, no echo reply. Filler and cancellation do not corrupt the next turn. |
| ☐ Wake words | FW-013, FW-021 | Both “Mikrobi” and “Figyelj, Robi” pass quiet, near-miss and own-output trials. Works offline. First ordinary audio is preserved. |
| ☐ Eyes | FW-014, FW-025 | Compare the established expression set and QR state with reference frames. Observe attention, thinking, buffering, timed emotion, sleep, errors, task badge and information line under voice load. |
| ☐ Earcons | FW-026, FW-056, PR-008 | Explicit start, falling end, completion and offline feedback are recognizable. Approve visual-only automatic resume as a deliberate change. No contaminated first syllable or cue during reply. |
| ☐ Controls and battery | FW-024, FW-042 | Volume, button abort, dimming, battery/charging warnings, renewed wake and low-power update refusal work after reconnect. |
| ☐ Admin | SV-026, SV-030, SV-040 | HA admins see device status, history, deletions, family/digests, tools, bag jobs, diagnostics, masked settings, story, voices and tuning. Deny direct and unauthorized access. |
| ☐ Households and memory | SV-025, SV-027, SV-034 | Two simultaneous scopes keep history, dated memories, corrections, family facts, limits, roles, tools and jobs separate. Delete and restart preserve isolation. |
| ☐ Voiceprint | SV-028–SV-030 | Explicit and introduction-based enrollment, uncertain/unknown, correction, speaker review, archive policy, low-space stop, clustering and forget work. Disabled mode has neutral identity. |
| ☐ Story | SV-031, FW-022 | Slower speech, pause, spoken tempo change, next-sentence admin change and cancel/continue from heard content work independently per session. |
| ☐ Home Assistant | SV-032 | Scoped status, on/off ambiguity, confirmation, brightness and bounded thermostat pass. One approved reversible operation is confirmed by state. Timeout cannot double-execute. |
| ☐ Bag BLE | FW-033–FW-035 | Scan, choose between named bags, rename, contents, brightness, play, animation, playlist and removal work. Lost ACK recovers. Verify actual resource and radio release. |
| ☐ Bag cloud | SV-037–SV-040, FW-035 | Claim, catalog, lease, text/photo magic, busy response, cancel, progress, delayed upload, desired/actual sync and one completion. Interrupted restart never pays or writes twice. |
| ☐ Camera and vision | FW-030, FW-032, SV-036 | Explicit capture returns a description and photo-magic input. Deny concurrent, expired, wrong-purpose or oversized requests. Release camera and temporary bytes. |
| ☐ Wi-Fi QR | FW-031, FW-046, FW-047, SV-061 | Offline setup, saved-network outage, user request, correct join, rejected input, timeout, cancel and return to existing network. No private QR data in logs. |
| ☐ Transit departures | SV-035, SV-039, FW-036 | Spoken question, next departure, active line, stale/empty behavior, four windows, Budapest DST and quiet hours. One eligible notice then idle, no dialogue pollution. |
| ☐ Remote audio tuning | SV-033, FW-028 | Read supported controls, change and read back effective/pending settings, refuse invalid or stale values, persist through reboot and restore safe values. |
| ☐ Web demo | SV-041, SV-042, SV-056, PR-011 | Demo web entry and headless challenge and anonymous speech session succeed on the isolated route. Deny replay, quota overflow, household tool use and storage. Validate negotiated media duration. Public enablement is a separate owner decision. |
| ☐ OTA and recovery | FW-038–FW-042, FW-045, FW-048, FW-053, SV-043, PR-012 | Two own builds, local offline validity, interrupted download, failed pending boot, partial pack, previous schema and service reversal all recover. |

### Record of decision

Use one row per gate, including failures. No live result is implied by these placeholders.

| Build pair and gate | Cohort, valid / attempts | Baseline → candidate, units and tails | Failures and owner observation | Undo tested | Decision |
|---|---|---|---|---|---|
| Pending | Pending | Pending | Pending | Pending | Open |

Deferred beyond phase 1 are microphone and other hardware changes, voice barge-in, multi-tenant product operations, secure boot, flash encryption, signed releases and factory provisioning. Preserve the interfaces needed for those choices. Additional provider experiments from unmerged branches do not replace the required behavior.
