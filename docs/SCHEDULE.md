# Phase 1 joint schedule

**Plan for 21–24 calendar days** with the proposed 72-hour daily trial. Allow **25–28 days** with the existing seven-day trial. These estimates assume the owner can staff one four-hour T25S slot every day and approve live operations when scheduled. The first Hungarian conversation on the host takes an estimated **12–16 working hours** across D1–2. Only the separately approved W7 cutover changes production.

The [server and shared backlog](TASKS.md) and [firmware backlog](../../mikrobi-firmware/docs/TASKS.md) contain **152 active tasks** (60 SV, 24 PR and 68 FW). The nine [retired IDs](TASKS.md#retired-ids) have no bookings. The [firmware schedule](../../mikrobi-firmware/docs/SCHEDULE.md) uses the same waves and windows.

## Planning assumptions

| Resource | Basis of estimate |
|---|---|
| AI sessions | Four concurrent Codex/Claude sessions with distinct output trees, up to 8 active hours per lane per day. 7 S (≤15 min), 118 M (≤45 min), 27 L (≤2 h). Split larger work. Task estimates total **94 h 10 min**, including tests and handoff. The three later cleanup sessions add **90 min of agent effort**, for **95 h 40 min** in total. Perfect division by four gives a lower bound of 23 h 55 min. Dependencies, CI and hardware determine elapsed time. |
| Host milestone | W0 and W1 together book 35 h of agent effort across four lanes. Allow 12–16 working hours for dependencies, cross-model review, clean builds, integration and a capped live listening check. |
| Robot and operator | One T25S, one console, one operator for all board, Pi and route work. **16 slots**, one per day, each up to 4 h. Tasks occupy **40 h 30 min** overall. Reserve up to 64 h including staging, safe return and spare capacity. Keep at least 60 min per window outside the listed task minutes for setup and return. Rebook before running over. |
| Owner | **12 h 35 min** of decisions, review, listening and attendance, often during trials. An owner who also operates the bench must cover those windows too. Reserve PR-023 (20 min live providers), PR-024 (45 min Pi) and PR-018 (45 min Pi) outside robot slots. These use sim clients. Allow no concurrent live operations. |
| Calendar | D1–2 cover the host milestone. Fourteen daily windows cover baseline through rehearsal. Cut over in B15 on D17, wait ≥72 real hours, review in B16 on D21, then allow up to three extra days for integration or retests. Long negative playback runs are inside B1, B3 and B12. No clock compression for real use. |
| Holds | Assumes reviewed ports and rights, working toolchains and provider access, safe installed layout, working archived rescue, independent acoustic pickup, authorized operator and sufficient everyday traffic. A missed window costs at least the next available slot. Material changes reopen affected gates. Major redesign, unresolved rights and unavailable equipment are outside the range. |

The [daily-use rule](MIGRATION.md#daily-use-rule) is an **owner choice**. The shorter proposal keeps ≥50 completed real turns and requires ≥10 in each of three 24-hour periods, including two overnight transitions and the named journeys. Prior churn, fault and structured quality tests support this minimum. It gives weaker evidence for rare events and weekday variation. Keep seven consecutive days with ≥50 turns across ≥5 days unless explicitly shortened. Extend sparse runs and restart the clean interval after material fixes.

## Start together

These four tasks have no prerequisites or shared edit paths. Each also owns `tests/<ID>/` in its repository. Record the repository revisions and proposed `v1.0-draft3` on reservation. No hardware, external access or live change is needed to start.

| Lane | Task | Exclusive edits | First handoff |
|---|---|---|---|
| A | PR-001 · 15 min | Server `contracts/metrics/`, `docs/SCORECARD.md` | Numeric baselines, scoring and owner decisions for PR-005 and the trace tools |
| B | FW-058 · 40 min | Firmware `components/hal/`, `host/CMakeLists.txt`, `host/cmake/` | Portable HAL signatures and host source registration |
| C | FW-003 · 40 min | Firmware `docs/provenance/` | Host and target rights, model and asset dispositions |
| D | SV-003 · 35 min | Server `docs/provenance/` | Server port, provider and dependency rights |

PR-005 alone edits the v1 document and voice vectors. PR-028 owns the shared schema and binding checks. PR-016 owns service schemas and fixtures. Consumers pin those revisions read-only. PR-001 coordinates firmware scoring through its reviewer without editing the sibling repo. Reserve each successor's **Own** paths before starting it.

## Wave exits

Use the [server](SCORECARD.md) and [firmware](../../mikrobi-firmware/docs/SCORECARD.md) scorecards for exact cohorts and thresholds. These summaries identify promotion decisions. M0 is the physical reference dataset collected in W2. W0 freezes how to score it before any candidate results. For every exit publish revisions, attempts, failures, distributions, deltas and tested undo per [MIGRATION](MIGRATION.md#measurement-contract). Earlier passes guide development. W6 repeats the release matrix and W7 adds actual daily-use acceptance.

| Wave | Nominal day | Tasks | Agent effort | Robot slots and task time | Owner | Required exit |
|---|---|---:|---|---|---:|---|
| W0 · Contracts and host foundations | D1 | 22 | 12 h 25 min | — · 0 min | 55 min | Freeze metrics, HA headroom and the approved corpus in PR-001. PR-005/PR-028/PR-016 freeze the v1 schema, bindings contract, services and denial vectors. Establish the locked host and server CI jobs. Approve reuse before importing anything. Both host builds and the locked server harness run offline. |
| W1 · Hungarian conversation on the sim robot | D1–2 | 37 | 22 h 35 min | — · 0 min | 30 min | Pass synthetic golden audio, eye parity, independent v1 decoders and N=4 isolation with two active households (PR-017, SV-064). Require commit and nightly fleet CI, coverage and property tests (SV-065), stack checks and map fixtures (FW-068), and the first joint cleanup (PR-029). PR-023 requires a live Hungarian host exchange, audible answer and follow-up with owner approval. No IDF target or T25S needed. |
| W2 · T25S builds and the M0 reference | D3–4 | 22 | 14 h 10 min | B1–B2 · 300 min | 100 min | Identify A and its rescue archive. Freeze physical M0 with PR-020/PR-003. Both ESP-IDF profiles build from the same core, ≤3.5 MiB packaged, settings and app-only preflight pass. Confirm isolated Pi ingress and route denial using the sim client. No app install, settings migration or route switch. |
| W3 · Boot, speech and latency on the robot | D5–7 | 8 | 4 h 45 min | B3–B5 · 525 min | 120 min | Pass local boot, offline phrases, rollback, kernel and credential checks. Select TLS, model and cue. Measure the separate local acknowledgement at ≤100 ms median. PR-019/PR-008 require visible wake ≤50 ms, warm upload and resume ≤100 ms medians, warm upload p95 <200 ms, clean tail ≤100 ms median, audible answer ≤1.5 s median and ≤2.5 s p95, local abort ≤100 ms maximum and no quality regression. |
| W4 · Household parity | D8 | 19 | 12 h 10 min | B6 · 180 min | 50 min | SV-034, FW-029 and PR-009 pass 100 interleaved turns with zero scope leaks, story, HA, memory, voiceprint, private admin, tuning, battery, controls and eyes. Idle internal ≥95 KiB, voice ≥40 KiB, largest internal DMA ≥32 KiB and core 1 idle ≥25% with eyes. |
| W5 · Peripherals and demo | D9–10 | 22 | 14 h 20 min | B7–B8 · 285 min | 80 min | FW-037/FW-052 and PR-010 pass QR, camera, BLE, cloud, transit and v1 demo success and failure paths. Require ≥20 real BLE handoffs, ≥40 KiB mixed internal low-water, ≥32 KiB largest DMA and no lost capture or unexplained underruns. |
| W6 · Release qualification and rescue | D11–16 | 17 | 12 h 05 min | B9–B14 · 885 min | 210 min | Confirm both Mikrobi slots, OTA/pack recovery, 100-cycle churn, battery policy, CI and ARM64 package. Prove Supervisor/route reversal and Pi load. PR-027/PR-022 requalify the release pair. PR-012 verifies prior native and full archived legacy recovery ≤30 min each. Require every pre-cutover row and every parity journey. Restore A pending approval. |
| W7 · Cutover, daily use and acceptance | D17–21 | 5 | 1 h 40 min | B15, then B16 · 255 min | 110 min | PR-013 flashes both qualified Mikrobi slots and switches the matching server and writer. PR-026 observes real use. FW-043 and SV-048 audit both sides, then PR-014 requires all rows, a final turn, tested rescue and owner sign-off. |

## Parallel sessions

Each task appears once in this booking. Arrows order work within each lane. Wait for **all** listed prerequisites in TASKS across lanes and the previous wave exit. An empty lane is available for tests, retries and review. Dedicated build and fixture roots avoid shared writers. A lane holding an operator reservation can prepare offline checks, then pause for its slot. Only one operator touches live targets. A blocked exit never authorizes a live shortcut.

| Wave | A | B | C | D |
|---|---|---|---|---|
| W0 | PR-001 → PR-005 → PR-028 → PR-016 → SV-005 | FW-058 → FW-006 → FW-008 → FW-059 → FW-060 | FW-003 → FW-061 → FW-002 → FW-050 → FW-049 | SV-003 → SV-002 → SV-001 → PR-002 → SV-004 → SV-058 → SV-049 |
| W1 | SV-006 → SV-052 → SV-012 → SV-013 → SV-017 → SV-021 → SV-063 → PR-017 → SV-064 → PR-023 | FW-018 → FW-020 → FW-014 → FW-025 → FW-017 → FW-062 → FW-064 → FW-068 | FW-012 → FW-019 → FW-022 → FW-021 → SV-015 → SV-018 → SV-054 → FW-063 → PR-029 | SV-061 → SV-019 → SV-022 → SV-011 → SV-016 → SV-020 → SV-014 → SV-023 → SV-053 → SV-065 |
| W2 | FW-001 → FW-044 → PR-020 → PR-003 → PR-024 | FW-004 → FW-005 → FW-007 → FW-011 → FW-067 → FW-015 → FW-066 | FW-045 → FW-046 → FW-055 → FW-009 → FW-010 → FW-065 | SV-050 → SV-051 → FW-013 → FW-048 |
| W3 | FW-016 → FW-057 → FW-047 → FW-023 → FW-051 → PR-019 → PR-008 | FW-056 | — | — |
| W4 | SV-025 → SV-027 → SV-060 → SV-030 → SV-034 → PR-009 | SV-026 → SV-031 → SV-032 → SV-033 → FW-028 → FW-029 | SV-028 → SV-029 → SV-055 → SV-062 | FW-024 → FW-026 → FW-027 |
| W5 | SV-036 → SV-038 → SV-059 → SV-039 → FW-037 → FW-052 → PR-010 | SV-037 → SV-035 → FW-036 → FW-035 → SV-040 | FW-033 → FW-034 → FW-054 → SV-043 → SV-041 → SV-042 → SV-056 | FW-030 → FW-031 → FW-032 |
| W6 | PR-025 → FW-040 → FW-053 → FW-041 → FW-042 → PR-011 → PR-027 → PR-022 → PR-012 | SV-044 → SV-057 → SV-045 → SV-047 → PR-018 | SV-046 → FW-038 | FW-039 |
| W7 | PR-013 → PR-026 → FW-043 → PR-014 | SV-048 | — | — |

## Quality cleanup sessions

Reserve one dedicated joint session before closing every second wave. PR-029 includes the first 30 minutes at the W1 exit. Budget 30 minutes of agent effort on lane C at each W3, W5 and W7 exit, with offline input from both repositories. Follow the [firmware checklist](../../mikrobi-firmware/docs/QUALITY.md#cleanup-every-two-waves) and [server checklist](QUALITY.md#cleanup-every-two-waves), record findings and assign separate task owners for changes that need follow-up. These sessions require no bench or live operations.

## Robot reservations

Numbers in parentheses are physical minutes from the task cards. Complete the synthetic portion of **Both** before physical execution. Use prepared images, automation and filtered capture. AI analysis and review can overlap collection. For a dependent task in the same slot, finish the previous check first and budget any remaining integration within its reservation. Move unfinished checks to a new slot. Never cut a cohort or skip the safe return to meet a booking.

| Slot | Exclusive order (min) | Total min | Approval or evidence |
|---|---|---:|---|
| B1 | FW-001 (30) → FW-044 (30) → PR-020 (120) | 180 | Read-only identity, reference kernel evidence, 20 resets, 100 safe cycles and ≥1 h negatives. Confirm equipment and archive. |
| B2 | PR-003 (120) | 120 | Freeze matched voice and acoustic baselines. Confirm ordinary A turn. Approve isolated Pi staging separately. |
| B3 | FW-016 (75) → FW-057 (90) | 165 | Authorize the first app-only write and failed-health return. Test both phrases, core load and ≥1 h negatives. |
| B4 | FW-047 (45) → FW-023 (60) → FW-051 (75) | 180 | Approve provisioning, native conversation and paired TLS trials on the isolated route. |
| B5 | PR-019 (90) → PR-008 (90) | 180 | Approve model spend, acoustic pickup, listening cues and media profile. |
| B6 | FW-029 (75) → PR-009 (105) | 180 | Approve reversible home and enrollment checks. Qualify full UI, speech memory and owner journeys. |
| B7 | FW-037 (90) → FW-052 (90) | 180 | Approve real peripheral work and bag readback. Measure voice during BLE. |
| B8 | PR-010 (105) | 105 | Close failure cases, demo isolation, jobs and journey parity. |
| B9 | PR-025 (45) → FW-040 (45) → FW-053 (90) | 180 | Authorize archived re-flash proof before the second native slot. Exercise interrupted updates. |
| B10 | FW-041 (90) → FW-042 (75) | 165 | Run release churn, power and boot tests. Owner selects the battery window. |
| B11 | PR-011 (90) | 90 | Compare isolated and mixed Pi load with three sim peers and one separate demo. |
| B12 | PR-027 (180) | 180 | Repeat remaining release device and feature gates, including ≥1 h negatives. |
| B13 | PR-022 (150) | 150 | Repeat acoustic blocks, abort matrix and per-stage timing on the frozen pair. |
| B14 | PR-012 (120) | 120 | Time two recovery paths with staged data, restore A and review the release decision. |
| B15 | PR-013 (105) | 105 | Approve a maintenance window, install both native slots and switch service, route and writer. Begin observation after a successful turn. |
| B16 | FW-043 (90) → PR-014 (60) | 150 | After the soak, repeat critical device and acoustic checks. Review the service audit, final turn, rescue inventory and owner decision. |

## Critical path and holds

1. **Contracts and rights → v1 on the host.** PR-005 and the common HAL unblock independent server and sim work. PR-017 and SV-064 join the lanes. PR-023 needs the provider budget and owner listening. CI doubles cannot close this decision.
2. **B1–B5.** Identify the real reference, verify the archive, build both IDF profiles and obtain the private Pi window (PR-024). No first write before M0, preflight and operator approval. Boot and identity precede the real speech, TLS, model and acoustic decisions.
3. **B6–B14.** Supervised household and hardware checks lead to archive proof, two-slot fault tests and frozen release qualification. PR-018 must finish before B11. Pi load, resource and acoustic evidence plus two successful timed return drills block cutover. Use the [runbook](MIGRATION.md#runbook) for recovery at every exit.
4. **B15 → PR-026 → B16.** Authorize the exact install, switch and undo together. Only the daily-use row and audits remain open at handover. Observe, compare, then obtain explicit acceptance. Keep the archive and matched service recoverable for the owner's retention period.

## Owner decisions

| Before | Decision needed |
|---|---|
| PR-001 and PR-023 | Freeze the synthetic Hungarian corpus, HA headroom and acceptance journeys. Confirm provider access, trial cost cap and listening availability. Decide whether the owner can run private robot-mic regression in place. |
| B1 and the first write | Name the sole operator, approve device downtime, confirm acoustic pickup and verify access to the matching archived binary, add-on, settings readers and recovery tools. Approve the exact staged route and credential provisioning separately. |
| B5–B10 | Confirm models and local cues from measurements, permitted HA and bag actions, retention and enrollment rules, battery policy, demo limits and N=4 target. Public demo activation remains a separate choice. |
| B14–B16 | Select the daily-use interval, rescue retention period, maintenance window, release artifacts and operator for cutover and recovery. Accept or revert the observed pair. |

The legacy service remains the production writer until cutover. With one board, approved hardware trials interrupt device availability. Restore the original pair between windows. If continuous robot use is required, arrange another matching board or delay trials. Additional coding lanes cannot remove those physical or approval waits.
