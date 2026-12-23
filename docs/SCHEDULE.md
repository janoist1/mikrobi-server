# Phase 1 joint schedule

Develop on the Mac. Reach a live Hungarian conversation on the sim robot in **12–16 working hours** over D1–2. Cross-build from W2. Reserve just one short architecture probe before the complete feature set passes on the sim. Household and peripheral development can proceed without the board. Only a separately approved W7 cutover changes production.

Plan **19–22 calendar days** under the existing seven-day rule, or **15–18 days** only if the owner chooses the [72-hour option](MIGRATION.md#daily-use-rule). Six scripted sessions replace sixteen daily slots. The [flash gate](MIGRATION.md#flash-gate) applies to every reservation. Keep the original pair A in service between trials.

## Planning assumptions

| Resource | Basis of estimate |
|---|---|
| Work | [Server and shared tasks](TASKS.md) and [firmware tasks](../../mikrobi-firmware/docs/TASKS.md) book **158 active tasks** (62 SV, 24 PR, 72 FW). The nine [retired IDs](TASKS.md#retired-ids) stay unbooked. FW-069 separates the one probe from FW-016 qualification. FW-070 and FW-071 keep board facts and adapter checks reusable for a later board. The [firmware schedule](../../mikrobi-firmware/docs/SCHEDULE.md) uses the same windows. |
| AI sessions | Four concurrent lanes with separate outputs, up to 8 active hours per lane per day. 6 S (≤15 min), 120 M (≤45 min), 32 L (≤2 h). Tasks total **100 h 10 min** including tests and handoff. Three additional cleanups bring the total to **101 h 40 min**. W0–W1 take 32 h 50 min, and the tasks moved out of W1 with PR-029 3 h 50 min. Allow for cross-model review and CI. |
| T25S | One board, one console, one exclusive operator. **20 h staffed + 15 h unattended = 35 h** of task time. Add 60 staffed minutes per session for setup and safe return. Reserve **26 operator hours and 41 board hours**. The previous 16 slots booked 40 h 30 min of bench work without a separate unattended allowance, plus at least 16 h for setup and return. |
| Availability | Replace the four-hour daily assumption with pre-agreed outages up to 14 h 45 min and split duty totaling up to 8 h 45 min on the longest day. Confirm this before scheduling. If unavailable, extend the calendar and rebook safely. One outage runs from preflight through verified return, including automated intervals. |
| Owner | **12 h 50 min** of approvals, decisions, listening and review can overlap operator time. Outside T25S bookings reserve PR-023 (20 min live providers), PR-024 and PR-018 (45 min Pi each) with sim clients only. Serialize live work. An owner operating the board must cover all staffed time as well. |
| Calendar | D1–7 cover the Mac work, B1 and separate service checks. D8–10 cover selection, qualification and both return drills. Start observation after D11 cutover checks. Allow seven full days, then audit on D19, or three full days then D15 if shortened. Include up to three extra integration/retest days. Delayed approvals, unavailable tools, rescue or evidence, longer cohorts, redesign and sparse traffic can extend this range. |

Keep seven consecutive days with ≥50 completed real turns across ≥5 days by default. The shorter proposal needs ≥50 turns, ≥10 per 24-hour period, two overnight transitions and the named journeys. It samples less weekday and rare-event variation. Extend insufficient traffic and restart after material fixes. PR-026 is normal use with passive counters, outside both bench totals.

## Start together

These four tasks have no prerequisites or shared edit paths. Each also owns `tests/<ID>/` in its repository. Record the repository revisions and `v1.0` on reservation. No hardware, external access or live change is needed to start.

| Lane | Task | Exclusive edits | First handoff |
|---|---|---|---|
| A | PR-001 · 15 min | Server `contracts/metrics/`, `docs/SCORECARD.md` | Numeric baselines, scoring and owner decisions for PR-005 and the trace tools |
| B | FW-058 · 40 min | Firmware `components/hal/`, `host/CMakeLists.txt`, `host/cmake/` | Portable HAL signatures and host source registration |
| C | FW-003 · 40 min | Firmware `docs/provenance/` | Host and target rights, model and asset dispositions |
| D | SV-003 · 35 min | Server `docs/provenance/` | Server port, provider and dependency rights |

PR-005 alone edits the v1 document and voice vectors. PR-028 owns the shared schema and binding checks. PR-016 owns service schemas and fixtures. Consumers pin those revisions read-only. PR-001 coordinates firmware scoring through its reviewer without editing the sibling repo. Reserve each successor's **Own** paths before starting it.

## Wave exits

Use the [server](SCORECARD.md) and [firmware](../../mikrobi-firmware/docs/SCORECARD.md) scorecards without relaxing thresholds. Simulation, emulation and B1 cannot close device rows. Publish paired revisions, attempts, failures, distributions, deltas and undo under the [measurement contract](MIGRATION.md#measurement-contract). Task minutes below exclude the three additional cleanups and setup/return.

| Wave | Nominal day | Tasks | Agent effort | Robot | Operator min | Unattended min | Owner min | Required exit |
|---|---|---:|---|---|---:|---:|---:|---|
| W0 · Contracts and host foundations | D1 | 22 | 12 h 25 min | — | 0 | 0 | 55 | PR-001 freezes metrics, HA headroom and corpus. PR-005, PR-028 and PR-016 freeze v1 contracts, bindings and denial vectors. Approve reuse and establish the locked offline builds and harnesses. |
| W1 · Hungarian conversation on the sim robot | D1–2 | 34 | 20 h 25 min | — | 0 | 0 | 20 | Closes with SV-021, SV-054, FW-062, SV-063, PR-017 and PR-023 with doubles: eyes, two-way decoding and a scripted conversation. The exit itself stays open until PR-023 has had its live Hungarian answer and follow-up on the host. |
| After the first real conversation | open | 6 | 3 h 50 min | — | 0 | 0 | 10 | Moved out of W1 on 2026-12-22 by the owner: FW-063, FW-064, FW-068, SV-064, SV-065 and PR-029. Golden audio, N=4 isolation, fleet CI, coverage, properties and stack/map fixtures come with them. |
| W2 · Target builds and one risk probe | D3–4 | 25 | 17 h 30 min | B1 | 30 | 0 | 85 | Freeze available M0 evidence and gaps. Build both profiles, enforce ≤3.5 MiB, maps, stacks, QEMU and rescue dry runs. PR-024 checks isolated Pi ingress and route denial. Schedule FW-069 immediately after the first integrated build. Only W5 waits on its result. |
| W3 · Household parity on the sim | D5 | 17 | 11 h | — | 0 | 0 | 0 | SV-034 runs the full household journeys with simulated controls, eyes, battery, tuning and audio. Require zero scope leaks in 100 interleaved turns, story, HA doubles, memory, enrollment and private admin denials. |
| W4 · Peripherals, recovery and release preparation | D6–7 | 28 | 20 h 05 min | — | 0 | 0 | 20 | FW-037 passes QR, camera, BLE, cloud and transit on doubles. Pass demo isolation, load, OTA and migration faults, reversal, ARM64 smoke and scripted dry runs. PR-018 proves actual isolated route undo with a sim client. Freeze all images and test variants. |
| W5 · Device selection and parity | D8–9 | 12 | 7 h 45 min | B2–B3 | 495 | 495 | 280 | Finish M0 before comparison. Prove boot, wake, recovery, identity, TLS, cue, acoustics, local abort and listening. Select profiles. Confirm household and peripheral journeys, memory, real BLE handoffs and audio integrity. |
| W6 · Release qualification and rescue | D10 | 9 | 5 h 30 min | B4 | 465 | 360 | 190 | Pass two-slot and interrupted updates, churn, battery, Pi load, every parity journey and all pre-cutover rows on the frozen pair. Rehearse both returns ≤30 min each. Leave A in charge. |
| W7 · Cutover, daily use and acceptance | D11–19 or D11–15 | 5 | 1 h 40 min | B5 → PR-026 → B6 | 210 | 45 | 110 | Install two qualified slots with the matching service, route and one writer. Observe daily use. Require both audits, release-critical repeats, every row, a final turn, tested rescue and explicit acceptance. |

## Parallel sessions

Arrows serialize each lane. Wait for **all Needs** in both task lists across lanes and the previous wave exit, with one exception. Book FW-069 in W2 without blocking W3–W4 Mac work. Resolve findings offline before W5 and verify corrections in B2. Use idle lanes for fixture preparation, reviews and automated report checks. Stage scripts, conditional steps and artifacts offline. Within a batch require each predecessor’s evaluated pass before advancing.

| Wave | A | B | C | D |
|---|---|---|---|---|
| W0 | PR-001 → PR-005 → PR-028 → PR-016 → SV-005 | FW-058 → FW-006 → FW-008 → FW-059 → FW-060 | FW-003 → FW-061 → FW-002 → FW-050 → FW-049 | SV-003 → SV-002 → SV-001 → PR-002 → SV-004 → SV-058 → SV-049 |
| W1 | SV-006 → SV-052 → SV-012 → SV-013 → SV-017 → SV-021 → SV-063 → PR-017 → SV-068 → SV-069 → PR-023 | FW-018 → FW-020 → FW-014 → FW-025 → FW-017 → FW-062 → FW-072 | FW-012 → FW-019 → FW-022 → FW-021 → SV-015 → SV-018 → SV-054 | SV-061 → SV-019 → SV-022 → SV-011 → SV-016 → SV-020 → SV-014 → SV-023 → SV-053 |
| Moved | SV-064 | FW-064 → FW-068 | FW-063 → PR-029 | SV-065 |
| W2 | FW-001 → FW-044 → PR-020 → PR-024 | FW-004 → FW-065 → FW-066 → FW-070 → FW-005 → FW-011 → FW-067 → FW-071 → FW-015 → FW-069 | FW-007 → FW-009 → FW-045 → FW-010 → FW-056 | SV-050 → SV-051 → FW-046 → FW-055 → FW-013 → FW-048 |
| W3 | SV-025 → SV-027 → SV-060 → SV-030 → SV-034 | SV-026 → SV-031 → SV-032 → SV-033 → FW-028 | SV-028 → SV-029 → SV-055 → SV-062 | FW-024 → FW-026 → FW-027 |
| W4 | SV-036 → SV-038 → SV-059 → SV-039 → SV-057 → SV-045 → SV-047 → PR-018 | SV-037 → SV-035 → FW-036 → SV-040 → FW-035 → FW-037 → FW-039 | FW-033 → FW-034 → FW-054 → SV-041 → SV-042 → SV-056 → SV-046 | FW-030 → FW-031 → FW-032 → SV-043 → FW-038 → SV-044 |
| W5 | PR-003 → FW-016 → FW-057 → FW-047 → FW-023 → FW-051 → PR-019 → PR-008 → FW-029 → PR-009 → FW-052 → PR-010 | — | — | — |
| W6 | PR-025 → FW-040 → FW-053 → FW-041 → FW-042 → PR-011 → PR-027 → PR-022 → PR-012 | — | — | — |
| W7 | PR-013 → PR-026 → FW-043 → PR-014 | SV-048 | — | — |

## Quality cleanup sessions

Reserve one dedicated joint session before closing every second wave. PR-029 includes the first 30 minutes, after the first real conversation. Budget 30 minutes of agent effort on lane C at each W3, W5 and W7 exit, with offline input from both repositories. Follow the [firmware checklist](../../mikrobi-firmware/docs/QUALITY.md#cleanup-every-two-waves) and [server checklist](QUALITY.md#cleanup-every-two-waves), record findings and assign separate task owners for changes that need follow-up. These sessions require no bench or live operations.

## Robot reservations

Use the [flash gate](MIGRATION.md#flash-gate) and [runbook](MIGRATION.md#runbook). Each row is one command and one continuous reservation. A session can include multiple individually approved writes for a planned comparison or recovery test. Parentheses give **operator/unattended** minutes. The last column includes the additional staffed hour. Agent review overlaps capture. Budget each timed run once. Validate durations in rehearsal and extend or rebook before overrunning. Never shorten cohorts or recovery. These are estimates for complete cohorts. B2 reserves the full baseline allowance even if existing evidence releases time. Reuse an observation only for identical revisions, conditions and denominators. Keep selection and release repeats separate.

| Session | Ordered tasks (min) | Operator min | Unattended min | Direct min | Reserved |
|---|---|---:|---:|---:|---|
| B1 | FW-069 (30/0) | 30 | 0 | 30 | 1 h 30 min |
| B2 | PR-003 (60/180) → FW-016 (60/15) → FW-057 (15/75) → FW-047 (45/0) → FW-023 (15/15) → FW-051 (15/60) → PR-019 (30/60) → PR-008 (30/30) | 270 | 435 | 705 | 12 h 45 min |
| B3 | FW-029 (15/45) → PR-009 (60/15) → FW-052 (60/0) → PR-010 (90/0) | 225 | 60 | 285 | 5 h 45 min |
| B4 | PR-025 (45/0) → FW-040 (45/0) → FW-053 (90/0) → FW-041 (30/60) → FW-042 (30/45) → PR-011 (15/75) → PR-027 (60/90) → PR-022 (30/90) → PR-012 (120/0) | 465 | 360 | 825 | 14 h 45 min |
| B5 | PR-013 (105/0) | 105 | 0 | 105 | 2 h 45 min |
| B6 | FW-043 (45/45) → PR-014 (60/0) | 105 | 45 | 150 | 3 h 30 min |
| Total | Six sessions | 1200 | 900 | 2100 | 41 h |

- **B1** checks RAM and contiguous DMA with TLS, Opus, both wake models and display active, headroom on each core and duplex I2S/codec stability. Use isolated synthetic load. Restore A immediately.
- **B2** starts on A for missing controlled cases, including ≥1 h negatives and 100 safe cycles as needed. Verify A, then test failed health, native dispatch, ≥1 h candidate negatives, provisioning and paired TLS. Select voice and cues with independent pickup. Restore A.
- **B3** requires review of B2 voice and identity results before enabling supervised effects. Check speech memory, supervised enrollment and reversible HA, then ≥20 real voice/BLE handoffs, QR, camera, bag readback, transit and demo contention. Reconcile effects and restore A.
- **B4** starts after the B3 parity decision. Keep both native slots through fault, load and recovery work to avoid another archive cycle. Prove archived re-flash before replacing the last legacy slot. Run ≥100 cycles over ≥60 min, power and Pi comparisons, ≥1 h release negatives, parity, acoustics, abort and both rescues. Restore A.
- **B5 and B6** require separate approvals before and after the daily trial. Only B5 installs and switches production. B6 audits the unchanged pair. Keep the accepted pair or execute approved recovery.

## Critical path and holds

1. **Contracts and rights → v1 on the host.** PR-005 and FW-058 unblock server and sim. PR-017 joins them. PR-023 needs capped provider access and owner listening. CI doubles cannot close this decision.
2. **Target and sim → qualification.** FW-004 → FW-065 → FW-066 starts continuous target checks. Verify the archive and freeze the W2 M0 snapshot before B1. The main development path runs through FW-015, SV-034, FW-037, FW-039, SV-047 and PR-018. Join the probe result and complete M0 on unchanged A before scoring C. Late radio, acoustics or memory failures can reopen multiple rows. Reproduce offline and requalify affected cohorts.
3. **Selection → release.** PR-008, PR-009 and PR-010 precede archive proof and two-slot tests. FW-042 fixes the release profile. PR-011 measures the Pi with three sim peers, one T25S and a separate demo. PR-027 and PR-022 repeat the release matrix. PR-012 blocks cutover until both timed rescues pass.
4. **B5 → PR-026 → B6.** PR-013 needs fresh authority for each installation, switch and undo. Only daily acceptance and its audits may remain open. Join FW-043 and SV-048 in PR-014. Keep the archive and matching service recoverable for the agreed retention period.

## Owner decisions

| Before | Decision needed |
|---|---|
| PR-001 and PR-023 | Freeze corpus, HA limits and journeys. Approve provider cap and listening. Decide whether to run cleared private comparisons in place. |
| B1 | Confirm approved outage, single operator, recovery access, installed layout, prior readers and matching archived app and add-on. Verify safe unattended limits for later sessions. |
| B2–B4 | Confirm independent pickup, staged route, credentials, spend, profiles, cues, enrollment, permitted HA/bag effects, battery, demo limits, N=4 and specific faults. Public activation remains separate. |
| B5–B6 | Choose the observation rule, rescue retention, maintenance window, release artifacts and operator. Accept or revert. |

The legacy service remains the production writer until cutover. If uninterrupted robot access is essential, arrange a matching second board or delay trials. The installed T25S still needs its own release evidence.
