# Server and shared work breakdown

**63 server tasks and 24 shared tasks** · 53 h 35 min of agent effort (39 h 25 min SV and 14 h 10 min PR). Count each PR once here. [Calendar](SCHEDULE.md) · [Firmware tasks](../../mikrobi-firmware/docs/TASKS.md) · [Protocol](PROTOCOL.md) · [Measurement and rollback](MIGRATION.md).

## How to take one task

Use the [joint booking](SCHEDULE.md#parallel-sessions) for wave order and the **Needs** list for hard dependencies across lanes. Claim the task, paths, build revisions and shared protocol revision (`v1.0`, frozen by PR-005) before editing. W0 freezes scoring. W2 freezes available M0 observations and the gap list. PR-003 completes matched A evidence in B2. Device rows stay open through sim exits.

Estimates include tests and handoff. **S** ≤15 min, **M** >15–45 min, **L** >45–120 min of agent effort. Split larger work. **Bench** adds direct **Operator** and **Unattended** robot minutes. **Owner** decisions, approvals and listening can overlap. **Calendar** shows minimum waits or service checks. Count timed cohorts once. The schedule reserves setup and return separately.

**SIM-only** uses no reserved robot time. This includes host tests, cross-builds, emulation, packaging and review of approved evidence. PR-023, PR-024 and PR-018 require separate live approval with sim clients. **BENCH-required** needs the physical robot under the [flash gate](MIGRATION.md#flash-gate). PR-026 observes daily service outside [operator windows](SCHEDULE.md#robot-reservations). Only FW-069 uses the T25S before sim feature completion. Its result gates W5, leaving W3–W4 development independent.

**Own** lists future edit boundaries, relative to this repository. Each task also owns a Python namespace under `tests/`. Use the lowercase ID with an underscore, such as `tests/sv_004/` or `tests/pr_028/`. Keep its synthetic data in that directory's `fixtures/` subtree. Consumer tests read shared vectors without editing them. Directory ownership includes all descendants. Shared build files and parent composition stay with the explicitly named owner. Each component registers its own leaf metadata. An integration owner connects modules through its own composition files. Ask the named owner to make any change to a shared build file, contract or module. A gate cannot be closed on a mock if it specifies a board or service outcome.

## Retired IDs

These nine IDs have no bookings or consumers. Keep the numbers reserved. No firmware task was retired.

| IDs | Removed scope | Retained coverage |
|---|---|---|
| PR-004, SV-007, SV-008, SV-009 | Prior wire fixtures, discovery, media translation and MCP bridge | PR-005 and PR-016 define v1. PR-003 measures the original pair. |
| SV-010, PR-006, PR-007 | Fixed reply, loopback and provider comparison with the old client | SV-063 and PR-023 use the sim robot. PR-024 stages the Pi. |
| SV-024, PR-015 | Dual-protocol assembly and eventual adapter removal | PR-017 gates v1. PR-014 verifies the final turn and rescue inventory. |

## Legacy path legend

All references are read-only. Source means a port candidate or behavioral reference, subject to the [architecture](ARCHITECTURE.md) provenance rules. New components follow the new specifications. No fork source, credentials or runtime data are part of this plan.

| Prefix | Base relative to the parent workspace unless noted |
|---|---|
| F | `firmware/xiaozhi-esp32/`, assessed at `009edb58` plus working changes |
| B | `firmware/boards/ai-chatbot-t25s/`, check against the installed board copy |
| S | `main/xiaozhi-server/` of the supplied `server-ai-robot` snapshot, reproducible from `server/xiaozhi-esp32-server` at `fork/ai-robot` revision `d1aba69b` |
| W | Same server subdirectory in `feat/web-demo` at `8340af0f` |
| H | `server/` including `ha-addons/` and `tools/` |
| T | `tools/` including `fw/` and `robot_cmd.py` |
| D | `docs/` in the legacy workspace. `OWN_STACK_ASSESSMENT.md` matches the verified assessment. |

Release evidence is tracked in the [scorecard](SCORECARD.md). The [joint schedule](SCHEDULE.md) is authoritative for dates and reservations. Read only approved source references. Never access recordings or private runtime data in a coding session.

## W0 · Contracts and host foundations

### PR-001 · Freeze the comparison contract

**S · 15 min** · **SIM-only** · **Bench** 0 min · **Owner** 15 min · **Calendar** 0 min

**Needs** none · **Lane** Evidence

**Own** `contracts/metrics/`, `docs/SCORECARD.md`

**Status** Done in W0. HA envelope and corpus approved by the owner on 2026-12-21 and pinned. See [evidence](evidence/PR-001.md).

Coordinate firmware scorecard changes with the firmware reviewer.

Define origin, cohort, sample clock, stage names, environment manifest, missing-value rules and privacy allowlist from MIGRATION.

- **Accept** Fix event names and times for resume, wake, cue, speech, each server stage and local abort. Give a wake, follow-up, abort and missing marker one expected row each. Agree reference (M0) HA health thresholds and fixture cohorts before candidate results.
- **Verify** Review both capture plans and score four fabricated records by hand.
- **Source** `D/OWN_STACK_ASSESSMENT.md` lines 477–540, `D/FW_PERF_REVIEW.md`

### SV-003 · Audit server reuse and dependencies

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 10 min · **Calendar** 0 min

**Needs** none · **Lane** Rights

**Own** `docs/provenance/`

**Status** Implemented in W0, see [evidence](evidence/SV-003.md).

Record per-port source, revision, owner, notices, allowed use, model provenance and provider constraints. Specify replacements for unclear rights.

- **Accept** All selected code, tests, dependencies, speech models, demo, prompt and media have a disposition. No unresolved import passes the package gate.
- **Verify** Compare pinned root license, component metadata and branch-specific changes. Review notices before porting.
- **Source** `S/../../LICENSE`, `S/pyproject.toml`, `W/core/demo/`

### SV-002 · Inventory the live reference and usage

**S · 15 min** · **SIM-only** · **Bench** 0 min · **Owner** 10 min · **Calendar** 0 min

**Needs** SV-003 · **Lane** Operations

**Own** `docs/bench/reference.md`

**Status** Implemented in W0, see [evidence](evidence/SV-002.md).

Identify pinned add-on and gateway behavior, legacy routes, supported device features, storage categories and current household acceptance journeys. Record uncertainties by owner.

- **Accept** Version-only manifest distinguishes the snapshot, actual service, optional demo branch and historical Pi notes. Each parity line has a trial and authority.
- **Verify** Compare FORK_REF, handler and test names and owner-reported use. PR-003 confirms the revision from allowlisted metadata with approval.
- **Source** `H/ha-addons/ai_robot_server/FORK_REF`, `D/SERVER_FORK.md`, `D/ADMIN_PANEL.md`

### SV-001 · Capture server stages without content

**M · 20 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** PR-001 · **Lane** Trace

**Own** `tools/legacy_timing/`

**Status** Implemented in W0, see [evidence](evidence/SV-001.md).

Create a numeric importer for legacy stage observations and synthetic tests for absent receive, PCM, endpoint, provider, send, queue and event-loop marks. Use existing filtered observations only.

- **Accept** A new turn cannot inherit a late callback. Missing stages stay null. Actual send is separate from first encoded packet. No stored payload or configuration.
- **Verify** Replay synthetic normal, aborted and missing-stage traces with a fake monotonic clock. Check overhead in PR-003.
- **Source** `S/core/utils/turn_timing.py`, `S/tests/test_turn_timing.py`

### PR-002 · Join traces and calibrate acoustic timing

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** PR-001 · **Lane** Evidence

**Own** `tools/compare/`

**Status** Implemented in W0, see [evidence](evidence/PR-002.md).

Build the shared importer, percentile report and same-recording acoustic onset procedure for nonprivate Hungarian stimuli. Keep fixture media outside reports.

- **Accept** Injected 100 ms delay recovered within 10 ms, mismatched IDs rejected, missing and failed turns counted. Legacy unmatched spans stay unknown.
- **Verify** Replay known offsets, outliers, censored turns and repeated ordinals. Check nearest-rank p95 by hand.
- **Source** `S/core/utils/turn_timing.py`, `D/FW_PERF_REVIEW.md`

### PR-005 · Publish native interoperability vectors

**M · 45 min** · **SIM-only** · **Bench** 0 min · **Owner** 10 min · **Calendar** 0 min

**Needs** PR-001 · **Lane** Contract

**Own** `docs/PROTOCOL.md`, `contracts/v1/`

**Status** Implemented in W0, see [evidence](evidence/PR-005.md).

Freeze v1 voice envelope, negotiation, binary streams, capture finalization, abort, timeout, scope, resume, telemetry and robot, sim and demo profiles. PR-016 owns companion-service fixtures within the negotiated envelope.

- **Accept** Cover both directions at mandatory 20/60 ms and any offered 40 ms, final trim, downgrade, unsupported major, forged/expired principal, duplicate/gap/wrap, crossed close, cancelled writer, disabled overlap and wrong-route or wrong-profile denial.
- **Verify** Hand-check expected bytes, sample counts and terminal events against PROTOCOL. Require independent client/server runners later.
- **Source** New design from docs/PROTOCOL.md

### SV-004 · Bootstrap the independent add-on

**M · 45 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-002, SV-003 · **Lane** Runtime

**Own** `addon/build/`, `pyproject.toml`, `src/mikrobi/runtime/`, `uv.lock`

**Status** Implemented in W0. The hosted ARM64 image smoke passes. Owner decisions on the libgfortran exception and Eigen under MPL-2.0 are open, so the image is not distributed. [Evidence](evidence/SV-004.md)

Build a clean Python package, locked environment and base ARM64 image. Provide synthetic config, health and graceful shutdown. SV-051 owns the Supervisor manifest and ingress transport, and SV-050 owns routing.

- **Accept** Cold process starts with no fork import. Pinned native Opus and ONNX imports pass on ARM64. Base image defaults to no public listeners.
- **Verify** Build from a clean context, smoke-test startup and shutdown, inspect manifest and port allowlist.
- **Source** `H/ha-addons/ai_robot_server/Dockerfile`, `S/app.py`

### SV-005 · Resolve identities and quotas

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-002, SV-003 · **Lane** Scope

**Own** `src/mikrobi/identity/`

**Status** Implemented in W0, see [evidence](evidence/SV-005.md).

Define immutable principal, device allowlist, household feature scope, per-device usage and revocation boundary for v1 robot sessions and an explicitly isolated demo principal.

- **Accept** Unknown, revoked, mismatched and over-quota access denied before allocating providers. Two concurrent households cannot read each other's policy.
- **Verify** Use synthetic scopes and repeated quota races. Check redaction and untrusted claimed identifiers.
- **Source** `S/core/households.py`, `S/core/auth.py`, `S/tests/test_log_redact.py`

### PR-028 · Publish the executable v1 schema

**L · 60 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** PR-005 · **Lane** Shared schema

**Own** `contracts/schema/` and `tools/schema/`

**Status** Implemented in W0, see [evidence](evidence/PR-028.md).

Publish the voice control JSON Schema and binary layout metadata with a pinned revision and digest. Supply deterministic checks for Python/C++ bindings and vector declarations. PR-005 retains ownership of voice vectors and PR-016 owns companion-service schemas and fixtures.

- **Accept** A clean schema check verifies control shapes and binary field positions, widths, endian and limits. Both endpoints pin the same digest and validate their bindings before PR-017. The independently checked vectors cover rules that depend on negotiation, ordering or session state.
- **Verify** Seed schema, binding and vector drift and require the relevant checks to fail. Prove an independently encoded known packet still matches the expected bytes.
- **Source** [Shared quality contract](QUALITY.md#contracts-before-implementation).

### PR-016 · Freeze tool, job and companion HTTP contract fixtures

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** PR-005, PR-028 · **Lane** Service contract

**Own** `contracts/services/`

**Status** Implemented in W0, see [evidence](evidence/PR-016.md).

Split common effect envelope, idempotency/restart, scope, release manifest base and HTTPS status/limit vectors from voice framing. Feature owners extend their namespaced fixtures.

- **Accept** Shared fixtures cover duplicate and changed operations, job ownership and restart, invalid grants, scoped asset/range and allowed/denied routes. Required schemas name sender, response, bound and timeout.
- **Verify** Both consumers check generated/synthetic fixtures against metadata before claiming a capability. Review with the shared contract owner.
- **Source** PROTOCOL.md and the legacy parity checklist.

### SV-058 · Build deterministic headless integration harness entry points

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-004, PR-005, PR-002 · **Lane** Test harness

**Own** `tests/harness/`, `tools/bench/replay/`
**Status** Implemented in W0, see [evidence](evidence/SV-058.md).

Create headless WSS/HTTP drivers, fake provider and clock contracts, HA/storage doubles, synthetic Opus and replay output. Consume shared fixtures read-only.

- **Accept** Normal, timed-out, backpressured, disconnected and cancelled turns produce expected packet and numeric stage counts. Fixture execution cannot call paid services or operate devices.
- **Verify** Repeat the same synthetic replay twice, inject a forbidden network call and verify denial. Extend consumer suites under their own task paths.
- **Source** H/tools/test_client.py, S/tests/test_turn_timing.py.

### SV-049 · Require server CI and static quality gates

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-004, SV-058 · **Lane** CI

**Own** `.github/workflows/ci.yml`, `tools/ci.sh`, `tools/gates/`, gate configuration and smoke targets.

**Status** Gate infrastructure delivered early by owner request. SV-004 owns the runtime and ARM64 baseline and SV-058 owns the headless harness. SV-065 replaces the smoke coverage target with separate session transition and abort/fencing modules and adds real properties. Register PR-017 conformance after PR-028 publishes the executable contract, plus SV-064 fleet and SV-051 package checks as they land. Hosted runs and different-model approval remain open. [Gate proof](quality/GATE_PROOF.md)

Run the locked [server quality commands](QUALITY.md#required-ci-on-every-commit) in CI and enforce the dependency and license allow-list. Register SV-065 coverage and property tests and SV-064 commit and nightly fleet runs as they land. Enforce module dependencies and the source-size budget. Provide required hooks for PR-017 conformance, SV-064 load and SV-051 package checks as they land.

- **Accept** A clean run passes format/lint, typing, compileall and pytest, test-only doubles deny network side effects and seeded architecture, >600-line or type defects fail CI. Track reviewed generated/vendor files separately.
- **Verify** Record commands and evidence for independent CI runs, with no paid, household or live add-on dependencies.
- **Source** New CI, using the locked package from SV-004.

## W1 · Hungarian conversation on the sim robot

### SV-006 · Own bounded sessions and timings

**L · 50 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-001, PR-001, PR-002, SV-003, SV-004 · **Lane** Engine

**Own** `src/mikrobi/sessions/core/`, `src/mikrobi/metrics/`

**Status** Implemented in W1, see [evidence](evidence/SV-006.md).

Build the per-socket mailbox, ordered writer, structured turn lifetime and numeric traces. Use the fixed admission interface supplied to SV-052 for workers.

- **Accept** 100 connect/cancel cycles return to initial active task count. Normal writes expire at 250 ms, cancel fences and interrupts the socket within 100 ms of local receipt, and stale callbacks cannot send. Queue caps observable, every completed test turn reports all applicable stage marks.
- **Verify** Inject late SDK callbacks, slow sockets and faulty providers. Verify timing schema against PR-002.
- **Source** `S/core/connection.py`, `S/core/utils/turn_timing.py`

### SV-052 · Implement bounded workers and cancellation deadlines

**L · 55 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-006 · **Lane** Workers

**Own** `src/mikrobi/runtime_workers/`

**Status** Implemented in W1, see [evidence](evidence/SV-052.md).

Split worker admission, native thread bridges, cancel dispatch and hard isolation from the session mailbox. Give work a turn epoch, lease and deadline. Prepare killable containment for blocking work that cannot cancel within budget.

- **Accept** At forced saturation, queued/running jobs remain inside caps. Mock stuck work has no live local execution by 100 ms from cancellation. No slot is handed out while prior work still owns it. Replace a terminated worker only after exit. Reject unverifiable hangs rather than carrying work into another turn.
- **Verify** Run at least 100 churn cycles with hung and slow workers, full data queues and late cross-thread callbacks. Measure max quiescence and ingress/worker queue ages.
- **Source** S/core/connection.py and the server scorecard.

### SV-061 · Define and implement the native credential transition

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-005, PR-005 · **Lane** Credential migration

**Own** `src/mikrobi/identity_migration/`, `docs/ops/device_identity.md`

**Status** Implemented in W1, see [evidence](evidence/SV-061.md).

Inventory legacy authorization semantics by schema only. Bind the existing device to the authorized household without trusting self-claimed identifiers. Require a separate owner-injected v1 credential. Preserve the existing credential for recovery on the legacy pair only.

- **Accept** Synthetic migration, rotation overlap, revocation and denial cases leave the legacy rescue credential usable. A discovery identifier or demo grant never authenticates native voice or companion HTTPS. No credential export.
- **Verify** Exercise two scopes, expired and wrong tokens, route replacement, interrupted enrollment and re-enrollment with synthetic clients. FW-047 repeats on hardware.
- **Source** S/core/auth.py, S/core/api/ota_handler.py, PROTOCOL.md.

### SV-011 · Decode audio and isolate VAD

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-006, PR-005 · **Lane** Media

**Own** `src/mikrobi/media/input/`

**Status** Implemented in W1, see [evidence](evidence/SV-011.md).

Decode mono Opus, reblock to 512-sample Silero windows, carry recurrent state per stream and separate VAD gain from ASR input.

- **Accept** No sample loss at 20/40/60 ms across chunk boundaries. Silence and transport gap differ. Interleaved sessions match independent runs.
- **Verify** Compare synthetic PCM lengths, labeled onset and silence with two simultaneous streams.
- **Source** `S/core/providers/vad/silero.py`, `S/core/connection.py`

### SV-012 · Bridge streaming Hungarian ASR

**L · 50 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-006, SV-005, SV-052 · **Lane** Speech

**Own** `src/mikrobi/providers/asr/`

**Status** Implemented in W1, see [evidence](evidence/SV-012.md).

Start one recognizer per turn with bounded PCM, callbacks, partial freshness, per-scope phrases and eligible empty-result retry.

- **Accept** An eligible empty stream retries once. Late final is fenced, recognizer closes on error and no phrase set crosses scopes. The speech SDK approved by the owner (`azure-speech-sdk` in the provenance ledger) must pass its pinned ARM64 import smoke. Until then the recognizer double is the only adapter.
- **Verify** Use deterministic callback ordering, reconnect and stalled SDK tests plus an approved provider smoke in PR-023.
- **Source** `S/core/providers/asr/azure_stream.py`, `S/core/providers/asr/phrases.py`, `S/tests/test_azure_stream_turns.py`

### SV-013 · Preserve Hungarian endpointing

**M · 25 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-011, SV-012 · **Lane** Speech

**Own** `src/mikrobi/media/endpoint/`

**Status** Implemented in W1, see [evidence](evidence/SV-013.md).

Port quick, complete, incomplete, manual and empty outcomes. Tune only with paired hesitation and command fixtures.

- **Accept** No extra splits on 400–900 ms pauses, named entities or unfinished clauses. Missing packets never count as silence. Report endpoint median and p95.
- **Verify** Sweep eligible short-command thresholds against the legacy classifier and verify manual stop, pauses and packet loss.
- **Source** `S/core/providers/asr/turn_end.py`, `S/tests/test_asr_turn_end.py`, `D/NOTES.md`

### SV-014 · Stream the gateway and persona

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-005, SV-006 · **Lane** Dialogue

**Own** `src/mikrobi/providers/gateway/`, `src/mikrobi/dialogue/prompt/`

**Status** Implemented in W1, see [evidence](evidence/SV-014.md).

Adapt the existing gateway, stable Hungarian persona, dynamic context, streamed text/functions and deadlines. Bound turns, recursion and usage.

- **Accept** Static prefix stays stable. Scope, usage and timeouts enforced, partial tool arguments cannot execute. First text and first segment distinct.
- **Verify** Run stubbed stream splits, cache-boundary, bad arguments, empty text and cancellation cases.
- **Source** `S/core/providers/llm/openai/openai.py`, `S/core/utils/prompt_manager.py`, `S/tests/test_prompt_cache_split.py`

### SV-015 · Synthesize segmented Hungarian audio

**L · 55 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-006, SV-003, SV-052 · **Lane** Voice output

**Own** `src/mikrobi/providers/tts/`

**Status** Implemented in W1, see [evidence](evidence/SV-015.md).

Port sentence splitting, pronunciation and robot timbre to Azure streaming SSML. Reuse an HTTP pool and handle partial or empty PCM.

- **Accept** Dates, numbers and abbreviations stay intelligible. No truncation on odd chunk sizes, no stranded producer on abort. Report first request and PCM.
- **Verify** Replay Hungarian text and irregular byte boundaries, compare segment expectations and stop before initial PCM.
- **Source** `S/core/providers/tts/azure.py`, `S/core/providers/tts/robot_fx.py`, `S/tests/test_tts_azure_segments.py`

### SV-016 · Pace output and bound cancellation

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-006, PR-005 · **Lane** Media

**Own** `src/mikrobi/media/output/`

**Status** Implemented in W1, see [evidence](evidence/SV-016.md).

Frame at 24 kHz, enforce Opus cap and age, pace v1 startup and playback by the negotiated clock. Fence abandoned playback.

- **Accept** 20/60 ms packets validate on independent decode. Queue ≤400 ms and ≤20 packets. Cancellation purges stale audio including partial final segments and interrupts a blocked output within the 100 ms local abort budget.
- **Verify** Replay blocked send, jitter, delayed cancellation and short final word. Verify real packet duration independently of hello.
- **Source** `S/core/utils/opus_encoder_utils.py`, `S/core/handle/sendAudioHandle.py`, `S/tests/test_tts_azure_abort.py`

### SV-017 · Coordinate automatic dialogue

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-013, SV-014, SV-015, SV-016 · **Lane** Engine

**Own** `src/mikrobi/dialogue/turn/`

**Status** Implemented in W1, see [evidence](evidence/SV-017.md).

Join ASR, intent, model and speech. Preserve short wake response, deterministic sleep, empty result feedback, optional filler, follow-up and cancellation.

- **Accept** No LLM request for eligible wake, empty or exit. Filler fires at most once after 2.5 s, carries a separate marker and never replaces an answer.
- **Verify** Simulate wake then follow-up, silence, delayed model and exit during synthesis. Verify the v1 drain boundary and explicit next state.
- **Source** `S/core/handle/receiveAudioHandle.py`, `S/core/utils/exit_phrases.py`, `S/core/thinking_filler.py`

### SV-018 · Stage the complete speech path

**S · 15 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-017, SV-058 · **Lane** Integration

**Own** `addon/speech/`, `tests/integration/speech/`

**Status** Implemented in W1, see [evidence](evidence/SV-018.md).

Compose the real provider path under trial limits with physical tools disabled. Prepare headless and on-robot comparisons.

- **Accept** Automatic and manual turns complete. Every successful short answer has receive through actual-send timings. Stalled provider yields a visible timeout.
- **Verify** Run synthetic headless provider smoke. PR-023 owns provider access and PR-024 stages the Pi. Check no effects, no consumer leak and an immediate return path.
- **Source** `S/tests/test_turn_timing.py`, `H/tools/test_client.py`

### SV-019 · Admit native sessions

**M · 25 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-005, SV-006, PR-005, PR-028, SV-061 · **Lane** Wire

**Own** `src/mikrobi/adapters/v1/hello/`

**Status** Implemented in W1, see [evidence](evidence/SV-019.md).

Implement authenticated path and subprotocol, feature intersection, frame offers, byte limits and deny-by-default admission.

- **Accept** All valid PR-005 offers select shared profiles. Unknown major, overlap, invalid client, expired auth and pre-hello media rejected.
- **Verify** Replay allowed sim and robot profiles, then swap their scopes and routes. Inspect denial costs.
- **Source** New protocol, `S/core/websocket_server.py` for scope checks

### SV-022 · Fence reconnects and correlate telemetry

**M · 25 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-019 · **Lane** Wire

**Own** `src/mikrobi/sessions/resume/`

**Status** Implemented in W1, see [evidence](evidence/SV-022.md).

Replace old socket ownership after auth, retain only bounded acknowledged context and issue fresh IDs. Correlate health and timing without permanent identifiers.

- **Accept** Previous scope mismatch and expired resume restore no context. No media or external effect replays. Numeric markers join PR-002.
- **Verify** Exercise expiry, process restart, duplicate admission and out-of-order callback. Inspect redacted reports.
- **Source** New protocol, `S/core/utils/device_status.py`

### SV-023 · Register bounded tool operations

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-005, SV-014, PR-016 · **Lane** Tools

**Own** `src/mikrobi/tools/registry/`, `contracts/tools/base/`

**Status** Implemented in W1, see [evidence](evidence/SV-023.md).

Implement typed capability registration, argument validation, effect IDs, expiry and direct responses for v1. Default deny unavailable methods.

- **Accept** Bad shapes and cross-household calls fail before dispatch. Duplicate in-flight operation runs once. No direct arbitrary model actions.
- **Verify** Compare v1 results with the typed fixture and a fake worker. Timeout a physical effect and require reconciliation.
- **Source** `S/plugins_func/functions/call_device.py`, `S/core/connection.py`

### SV-053 · Build the short-turn latency and quality comparison

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-013, SV-014, SV-015 · **Lane** Latency experiments

**Own** `tests/perf/reply/`, `tools/bench/reply/`

**Status** Implemented in W1 with doubles for recognition, synthesis and output, see [evidence](evidence/SV-053.md).

Compare the production-reference Sonnet gateway model with owner-approved low-latency options on fixed short Hungarian requests. Sweep only eligible endpoint thresholds, segmentation and pooled TTS. Provide reproducible model/config switches through the provider owners.

- **Accept** Per candidate produce endpoint, model, speakable segment, TTS PCM and send distributions, correctness/hesitation counts and estimated usage. Include fast-path coverage separately and select in PR-019 using acoustic targets.
- **Verify** Inject controlled model/TTS delays and replay labeled synthetic requests. Real provider calls occur only with owner approval in the joint trials.
- **Source** D/OWN_STACK_ASSESSMENT.md (“End of speech to audible answer”), pinned gateway reference.

### SV-054 · Qualify provider stop behavior on cancellation

**L · 50 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-052, SV-012, SV-014, SV-015, SV-016 · **Lane** Provider teardown

**Own** `src/mikrobi/providers/cancel/`

**Status** Implemented in W1, see [evidence](evidence/SV-054.md).

Qualify ASR, gateway and TTS cancellation hooks, HTTP stream closure and bounded native SDK stop. Contain any non-cooperative local blocking SDK in a terminable worker. Separate uncertain external effects from the voice turn and reconcile by ID.

- **Accept** Under stalled ASR, LLM and TTS and blocked socket writes, max local quiescence and remote cancellation dispatch ≤100 ms from local receipt. Zero callbacks publish stale work. Report provider stop acknowledgement when exposed, unknown provider backend completion otherwise. Unbounded local work fails qualification.
- **Verify** Use provider doubles here. PR-022 repeats against each approved real provider. Record fence, final local worker exit and remote cancel markers separately for PR-022.
- **Source** S/tests/test_azure_stream_turns.py, S/tests/test_tts_azure_abort.py.

### SV-020 · Read and write binary v1

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-011, SV-016, PR-005, FW-018 · **Lane** Media

**Own** `src/mikrobi/adapters/v1/media/`

**Status** Implemented in W1, see [evidence](evidence/SV-020.md).

Implement exact 16-byte framing, directional clocks, close counts, silence and gap policy. Validate the Python binding against the pinned PR-028 schema. Keep one decoder state per stream.

- **Accept** All PR-005 media cases pass. Reject invalid payload before decode. No double-counted prefix, dropped end or frame from an old turn.
- **Verify** Decode FW-018 fixtures, reverse directions, simulate duplicate, gap, padding and wrap.
- **Source** New protocol, `S/core/utils/opus_encoder_utils.py`

### SV-021 · Separate thinking from playout

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-017, SV-019, SV-020 · **Lane** Engine

**Own** `src/mikrobi/adapters/v1/turn/`

**Status** Implemented in W1, see [evidence](evidence/SV-021.md).

Map turn events, cues, filler, buffering, playback feedback, drain, explicit next state and cancellation to the shared engine.

- **Accept** Audio begins after media_begin and next capture follows final drain. Queue limits hold, cancel reaches local quiescence within 100 ms and speaking starts on actual playout.
- **Verify** Run fast and delayed first packets, one-frame reply, full queue, absent drain and simultaneous cancel scenarios.
- **Source** `S/core/handle/sendAudioHandle.py`, `S/core/utils/spoken_history.py`

### SV-063 · Compose the v1 server for sim robots

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-018, SV-021, SV-022, SV-023, SV-058, SV-054 · **Lane** Integration

**Own** `addon/v1/`, `tests/integration/v1/`

**Status** Implemented in W1, see [evidence](evidence/SV-063.md).

Connect one v1 listener, scoped identity, turn owner, media pacing, provider doubles and bounded tool registry. Expose a private test startup with no household access or effects.

- **Accept** Run 20 starts and 20 completed follow-ups with exact first and last samples and five clean cancels. Deny unsupported clients, wrong routes, forged identity and stale resume. Report handshake, packet rate and queue tails.
- **Verify** Run greeting, manual and automatic capture, blocked writer, keepalive and reconnect against the headless harness. PR-017 joins the C++ endpoint.
- **Source** [Protocol](PROTOCOL.md) and SV-058.

### PR-017 · Gate both implementations on interoperability

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** FW-062, FW-049, SV-063, SV-049, SV-054, PR-016, PR-028 · **Lane** Interop

**Own** `tests/integration/interop/`

**Status** Implemented in W1, see [evidence](evidence/PR-017.md).

Run the C++ sim robot against the Python v1 server in CI with independent two-way frame decoding. Exercise denied versions, corrupt control/media and abort against blocked endpoints.

- **Accept** All required vectors pass in both languages. No scope crossover, reaccepted retired IDs or stale output. Record one contract revision and both build identities.
- **Verify** Include mixed 20/60 ms profiles, optional accepted profile, malformed headers, stream padding, simultaneous cancellation and cross-scope resume. Exercise demo admission vectors now and re-run with SV-042 in W4 and before W5 trials.
- **Source** PROTOCOL.md interoperability gate.

### SV-068 · Stall a reply between the server and the robot

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** PR-017, FW-072 · **Lane** Interop

**Own** `tests/integration/interop/{check_stalled_reply,check_late_delivery,delivery}.py`

**Status** Implemented in W1, see [evidence](evidence/SV-068.md). The pin names a firmware with FW-072 and FW-073.

Hold the downlink of a reply in the PR-017 relay and deliver everything late at once. Excuse underruns in the dialogue check only by one late delivery that the relay has seen.

- **Accept** Stalls of 250, 300 and 400 ms at packets 3, 12 and 20 break no turn and cost no sample. The pause is the stall less what was buffered. One packet 120 ms late passes the dialogue rule and two fail. After a close 1007 or 1009 the robot reconnects.
- **Verify** The check fails against a firmware without FW-072. Underruns without a late delivery fail.
- **Source** PROTOCOL.md flow control.

### SV-069 · Keep the age of a conversation across reconnects

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-063 · **Lane** Interop

**Own** `src/mikrobi/sessions/resume/{records,ownership}.py`, `src/mikrobi/dialogue/turn/{history,turn}.py`, `addon/v1/talk.py`, `tests/integration/v1/test_age.py`, `tests/sv_022/test_age.py`

**Status** Implemented in W1, see [evidence](evidence/SV-069.md).

Date a resumed conversation from its last real activity instead of from the resume.

- **Accept** After 120 s without a voice or a reply the next turn starts with an empty context, across any number of reconnects. Inside the limit the context is kept. `resume_state` and the durable jobs do not change.
- **Verify** Real second handshakes: idle and then cut, reconnects in a row, a turn cut in its upload and in its reply. Offers below the end of a conversation.
- **Source** Open item of SV-063.

### SV-070 · A network pause does not cancel the reply on the server

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-016, SV-068, FW-076 · **Lane** Media

**Own** `src/mikrobi/media/output/stream.py`, `tests/sv_070/`, `tests/integration/interop/check_stalled_reply.py`

**Status** Implemented in W1, see [evidence](evidence/SV-070.md).

Tell a dead sound device from a quiet network by the playback reports, and cancel only the first after 1 s.

- **Accept** A device that has media and reports the same position ends its turn after about 1 s. Without reports the turn waits up to 10 s and is then cancelled once. After a pause no sample is lost and the server adds nothing to what was under way. A cancel in a pause is immediate.
- **Verify** Pauses from 0.5 to 9.5 s in virtual time. A pause of 3 s against the real sim robot, with and without its reports.
- **Source** Open item of FW-076.

### SV-064 · Exercise cross-household simulation in CI

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-063, FW-064, FW-063, PR-017 · **Lane** Load harness

**Own** `tests/integration/sim_load/`

**Status** Moved behind the first real conversation by the owner's decision of 2026-12-22. Open.

Drive the real headless C++ clients against the Python service in a reproducible local job. Feed FW-063 synthetic WAVs into the sim robot and compare received sample ranges, endpoint decisions and valid reply samples after drain with frozen expectations. Use two household scopes, shared local names, overlapping turns and strict mocked budgets.

- **Accept** Run N=2 per commit and N=4 nightly with the workload and thresholds in [QUALITY](QUALITY.md#required-ci-on-every-commit). No speech events, quotas, resume state or errors cross scope. Replacements fence only the affected session and a denied fifth peer spends nothing.
- **Verify** Seed a truncated prefix and require CI to fail the audio comparison. Repeat with a delayed sender, denied identity, duplicate resume and a terminated client. Export numeric evidence. Enable the demo case in the nightly job when SV-042 supplies the headless scenario. SV-046 adds the release load model.
- **Source** FW-064 and the [server scorecard](SCORECARD.md).

### PR-023 · Hold a Hungarian conversation with the sim robot

**M · 25 min** · **SIM-only** · **Bench** 0 min · **Owner** 20 min · **Calendar** 20 min live

**Needs** SV-053, PR-017 · **Lane** Sim acceptance · owner-controlled live check

**Own** `tests/evidence/w1-dialogue/`, `tools/talk/`

**Status** Automatic half implemented, live half open, owner only, see [evidence](evidence/PR-023.md).

First run scripted Hungarian WAV → v1 → ASR → dialogue → TTS → v1 → rendered audio and drain twice with local doubles. Then use an approved, capped provider session with live host mic and speaker for an actual Hungarian exchange and follow-up.

- **Accept** Observe a correctly understood request, relevant audible Hungarian answer, clean automatic follow-up, manual stop, cancel and retry. Owner confirms intelligibility and eyes. Record phase counters and costs only. Neither canned audio nor a host stopwatch closes a device gate.
- **Verify** Check automatic and manual paths, greeting, sleep and provider timeout. Verify no real tools or persistent household state. If live access is unavailable keep this exit open and keep CI offline.
- **Source** [Protocol](PROTOCOL.md) and the [sim robot](../../mikrobi-firmware/docs/ARCHITECTURE.md#sim-robot).

### PR-030 · Serve the real robot from the Mac for a trial

**S · 30 min** · **BENCH-required** · **Bench** 15 min · **Owner** 15 min · **Calendar** 0 min

**Needs** SV-063, PR-023 · **Lane** Sim acceptance · owner-controlled live check

**Own** `tools/talk/{home,home_server,folder}.py`, `tools/talk/home.sh`, `tests/pr_030/`

**Status** Implemented, run with the robot open, owner only, see [evidence](evidence/PR-030.md).

One command serves one T25S on one address of the home network, with the certificate and token that its firmware was built with.

- **Accept** The T25S holds a conversation with doubles and then with the capped live set. No other board or token gets a session.
- **Verify** Loopback tests with an invented certificate and token, then the owner's run.
- **Source** [Protocol](PROTOCOL.md) and PR-023.

### SV-065 · Require coverage and state-machine properties

**M · 45 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-049, SV-006, SV-016, SV-020, SV-022, PR-028 · **Lane** Server quality tests

**Own** `tests/quality/`

**Status** Moved behind the first real conversation by the owner's decision of 2026-12-22. Open.

Implement Hypothesis properties against real framing and session/abort entry points. Supply the test and coverage reporting entry points to SV-049, which owns workflow and quality tool configuration.

- **Accept** The suite meets the [statement, branch and example thresholds](QUALITY.md#required-ci-on-every-commit). Verify that malformed frames, invalid transitions and late callbacks cannot bypass bounds or cancellation fences.
- **Verify** Seed a framing defect, a stale-event defect and below-threshold coverage in a synthetic report. Each fails its respective gate. Restore and rerun clean.
- **Source** [Server quality gates](QUALITY.md#required-ci-on-every-commit).

### PR-029 · Establish the joint quality review cadence

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** PR-017, SV-064, SV-065, FW-068 · **Lane** Joint quality audit

**Own** `docs/quality/`

**Status** Moved behind the first real conversation by the owner's decision of 2026-12-22. Open.

Run the first two-wave cleanup session with both reviewers. Record the frozen interface revisions, audit findings, cross-model approvals, deliberate-break evidence and outstanding quality and release gates. Use the same evidence format in later cleanup sessions and keep approved release summaries keyed to the paired revisions.

- **Accept** Both repositories complete their architecture, duplication, dependency and test checklist. Each finding has a scoped fix or a tracked follow-up. Later sessions are booked in the joint schedule.
- **Verify** Walk the review record and a synthetic release summary. Require a seeded scorecard regression or a missing required observation to block the release decision.
- **Source** [Server quality](QUALITY.md) and [firmware quality](../../mikrobi-firmware/docs/QUALITY.md).

## W2 · Target builds and one risk probe

### PR-020 · Freeze the available M0 evidence and list unmatched cohorts

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 15 min · **Calendar** 0 min

**Needs** PR-002, FW-001, FW-002, SV-001, SV-002, FW-044 · **Lane** Reference

**Own** `tests/evidence/m0-resources/`

Freeze the A identity, existing admissible measurements and owner-approved passive numeric observations from normal use. Check resources, boot, negatives, voice and acoustics against the [measurement contract](MIGRATION.md#measurement-contract). No dedicated session or flash.

- **Accept** Publish comparable states, missing fields, attempts and failures. Separate the post-fix 77/15.5 KB and later ~58/10.4 KB observations. Preserve unknowns. Lock the gap list before B1 and reserve its controlled A cases in PR-003.
- **Verify** Reject changed revisions, clocks, loads or stimuli. Check coverage of ten resets per cohort, 100 safe cycles, ≥1 h negatives, FW-044 windows and all voice denominators. Unmatched observations earn no credit.
- **Source** D/OSSZEFOGLALO.md and D/OWN_STACK_ASSESSMENT.md.

### SV-050 · Specify and validate the Cloudflare route bundle

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-002, PR-005, PR-016 · **Lane** Routing

**Own** `addon/routing/`, `docs/ops/tunnel.md`

Define versioned isolated trial and eventual production route bundles for device WSS, HTTPS companion paths, the separate v1 demo entry and deny-by-default origin. Record precedence, health probes, origin restrictions, maintenance and whole-bundle undo, including the archived legacy route inventory for full rescue only.

- **Accept** Headless route matrix passes for all intended host/path/method combinations and has explicit denial for admin, direct origin, wrong protocol/Host and invalid demo selector. A synthetic restore switches the entire route bundle and keeps unrelated legacy devices stable.
- **Verify** Validate templates with fake tunnel, TLS termination and WebSocket upgrade probes. Real path checked in PR-024 and final bundle undo in PR-018.
- **Source** H/ha-addons/, D/PI_MIGRATION.md, D/HANDOFF.md.

### SV-051 · Package the Supervisor add-on and private ingress boundary

**L · 55 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-004, SV-049 · **Lane** Supervisor

**Own** `addon/supervisor/`

**Status** Package, day limit, status page and CI check implemented, see [evidence](evidence/SV-051.md) and [how it runs](ops/supervisor.md). The arm64 image was built and smoke-tested in hosted CI. It has never run under a real Supervisor or on the Pi.

Build the HA Supervisor manifest, separate slug/data volume/options schema, private ingress listener, health metadata and restricted service permissions. Package the ARM64 candidate for an isolated Supervisor test.

- **Accept** Clean build emits a pinned image digest and notices. Supervisor package schema passes. Start, restart and drain preserve synthetic state. Public origins cannot reach the ingress listener or private storage.
- **Verify** Validate with an isolated ARM64 Supervisor target when authorized and include configuration checks in CI. Actual Pi side-by-side smoke is part of PR-024.
- **Source** H/ha-addons/ai_robot_server/Dockerfile and run.sh.

### PR-024 · Stage v1 on the isolated Pi path

**M · 25 min** · **SIM-only** · **Bench** 0 min · **Owner** 20 min · **Calendar** 45 min Pi

**Needs** PR-023, SV-050, SV-051, SV-063, PR-020 · **Lane** Pi staging · owner-controlled live check

**Own** `tests/evidence/w2-staging/`

With approval run a sim client through an isolated candidate tunnel and Supervisor add-on with synthetic state. Pin separate ports and data. Check HA headroom beside production and prove how to withdraw the test bundle.

- **Accept** WSS and a synthetic companion HTTPS handler admit only the intended principal. Keep unfinished capabilities disabled. PR-018 checks the implemented endpoints. No public admin, direct origin, wrong path or demo crossover. Prior service, household writer and production routes remain unchanged.
- **Verify** Check native imports, startup, a turn, restart, denial, drain and removal of the test route. Authorize re-opening only for scheduled trials.
- **Source** SV-050 and SV-051.

## W3 · Household parity on the sim

### SV-025 · Serialize scoped storage and effects

**L · 60 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-005, SV-023 · **Lane** Storage

**Own** `src/mikrobi/storage/`

**Status** Implemented without the import interface, see [evidence](evidence/SV-025.md).

Add schema versions, single SQLite writer, transaction journal, household and device queries, durable operation IDs and read-only import interface.

- **Accept** Crash before or after commit gives one outcome. Reopening an uncertain HA or bag effect requires readback. Missing scope rejected.
- **Verify** Run restart, disk-full, duplicate intent and independent two-household queries.
- **Source** `S/core/utils/history_store.py`, `S/core/households.py`

### SV-026 · Protect HA ingress and overview

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-005, SV-022, SV-051 · **Lane** Admin

**Own** `src/mikrobi/admin/shell/`

**Status** Implemented in `addon/supervisor/`, beside the ingress of SV-051, without timings of turns, see [evidence](evidence/SV-026.md). Never opened through a real Supervisor.

Build private ingress routes and authorization/mutation checks, device/connection status, timings, numeric diagnostic summaries and masked settings.

- **Accept** Direct public, spoofed, non-admin and cross-scope access denied. Authorized status shows fresh, asleep and offline states without private data.
- **Verify** Run headless HTTP access matrix through simulated ingress and inspect tunnel allowlist.
- **Source** `S/core/admin/server.py`, `S/core/admin/diagnostics.py`, `S/tests/test_admin_api.py`

### SV-027 · Retain history and family context

**L · 50 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-025, SV-014 · **Lane** Memory

**Own** `src/mikrobi/memory/history/`

**Status** Implemented for one place per robot, see [evidence](evidence/SV-027.md).

Implement scoped full-text and spoken-turn history, day archives, compression and delete by turn/day/all. Export reader interfaces to SV-060.

- **Accept** Archive after three days, preserve ordering and incomplete-day behavior. Deleted turns are absent from history and replay after restart.
- **Verify** Use a simulated calendar, interrupted archive and scoped deletion with two synthetic households.
- **Source** `S/core/utils/memory_digest.py`, `S/core/utils/phrase_learning.py`, `S/plugins_func/functions/family_memory.py`

### SV-028 · Identify speakers locally

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-011, SV-012, SV-003 · **Lane** Voice ID

**Own** `src/mikrobi/voice/inference/`

Integrate approved local embeddings with one bounded worker, speculative processing, confidence tiers, short-turn smoothing and a neutral fallback.

- **Accept** ≤150 ms endpoint wait. Late, ambiguous and disabled results never assert a new certain speaker. Speaker match grants no privileges.
- **Verify** Replay approved synthetic labeled clips and compare false confident matches and timing with legacy. Simulate a hung model.
- **Source** `S/core/voiceid/engine.py`, `S/core/voiceid/tracker.py`, `S/core/voiceid/decide.py`

### SV-029 · Enroll, archive and forget voices

**L · 55 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-025, SV-028 · **Lane** Voice ID

**Own** `src/mikrobi/voice/profiles/`

Port explicit and introduction-based enrollment, consistency checks, adaptation and profile deletion. Provide a scoped archive interface for SV-055.

- **Accept** Uncertain samples never enroll as certain. Forget and disabled modes are visible, and late results cannot change a different profile.
- **Verify** Use synthetic profiles, restart, mixed speakers and denied updates. SV-055 covers archive and clustering.
- **Source** `S/core/voiceid/enrollment.py`, `S/core/voiceid/archive.py`, `S/core/voiceid/cluster.py`, `D/VOICEPRINT.md`

### SV-055 · Archive, review and delete voice records

**L · 50 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-029, SV-025 · **Lane** Voice archive

**Own** `src/mikrobi/voice/archive/`

Split archive, low-space limit, clustering and governed media review/deletion from enrollment. Provide scoped references and tombstones for admin and rollback.

- **Accept** Cutoff at 5 GB free disables archive writes without stalling replies. Cross-household review denied. Forget/delete removes indexes, derived clusters and authorized archive objects and survives replay.
- **Verify** Fault-inject low disk, partial archive, restart and repeated delete with synthetic record references.
- **Source** S/core/voiceid/archive.py, S/core/voiceid/cluster.py, D/VOICEPRINT.md.

### SV-060 · Build family facts, daily digests and phrase corrections

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-027, SV-014 · **Lane** Family context

**Own** `src/mikrobi/memory/context/`

**Status** Implemented without phrase corrections and not yet tried with a real model, see [evidence](evidence/SV-060.md).

Split editable family facts, dated digest notes, regenerate-today and phrase corrections from the core history store.

- **Accept** At most eight dated notes per finished day, edits visible on the next turn, deleted facts never replay and no correction or digest crosses households.
- **Verify** Use simulated calendar, interrupted digest, deletion and scope-denial cases.
- **Source** S/core/utils/memory_digest.py, S/core/utils/phrase_learning.py.

### SV-062 · Restore scoped speaker review in HA ingress

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-026, SV-029, SV-055 · **Lane** Voice admin

**Own** `src/mikrobi/admin/people/voice/`

Restore authorized enrollment review, playback, correction, cluster assignment, rebuild and deletion through private ingress.

- **Accept** Each voice workflow passes on scoped synthetic profiles. Foreign scope and disabled archive are denied. Confirmation precedes deletion, and deleted references remain unusable after restart.
- **Verify** Exercise ingress roles, archived playback permissions, interrupted rebuild and deletion with synthetic data. PR-009 confirms supervised behavior.
- **Source** S/core/admin/voices.py, S/tests/test_voiceid_review.py.

### SV-030 · Restore family and speaker administration

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-026, SV-027, SV-060 · **Lane** Admin

**Own** `src/mikrobi/admin/people/history/`

**Status** Conversations, facts and notes implemented with SV-026, see [evidence](evidence/SV-026.md). Making the notes of a day anew is not on the page, and speakers wait for SV-062.

Build history, family and digest workflows in private ingress. Voice review is owned by SV-062.

- **Accept** All history/family/digest workflows work across reload. Destructive controls require confirmation. Every item is scoped and content stays out of logs.
- **Verify** Test view/edit/delete/regenerate with two synthetic households and authorized and denied ingress.
- **Source** `S/core/admin/voices.py`, `S/core/admin/services.py`, `S/tests/test_voiceid_review.py`

### SV-031 · Restore story pacing and continuation

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-021, SV-026 · **Lane** Dialogue

**Own** `src/mikrobi/dialogue/story/`, `src/mikrobi/admin/story/`

**Status** Implemented without the admin part, see [evidence](evidence/SV-031.md). The next-sentence admin change needs SV-026.

Port story detection, slower voice, sentence pauses, per-session tempo overlay, next-sentence admin change and played-text continuation.

- **Accept** Two sessions keep separate tempo. Pause and speed change at a sentence boundary. Cancellation resumes from heard text only.
- **Verify** Verify rendered SSML and timed audio, cancel midway and ask to continue. Test simultaneous normal speech.
- **Source** `S/core/utils/story_mode.py`, `S/plugins_func/functions/story_tempo.py`, `S/tests/test_story_mode.py`

### SV-071 · Persona, quiz and riddles

**M · 60 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-027, SV-031 · **Lane** Dialogue

**Own** `src/mikrobi/dialogue/prompt/`, `src/mikrobi/dialogue/game/`, `src/mikrobi/memory/asked/`, `addon/v1/persona.py`

**Status** Implemented without a live provider, see [evidence](evidence/SV-071.md).

Give the robot an original Hungarian persona that a private `persona.txt` can replace. Let the model lead a quiz or riddles while the server keeps the game, the open question, the score and what the household was asked before.

- **Accept** One stable first message for all turns. A game goes on after a reconnect, ends on request or with another subject and asks no household the same twice.
- **Verify** Use synthetic riddles, cancel, restart, two robots of one household and two households. Hungarian phrases get positive and near-miss examples.
- **Source** `robot-prompt` stays on hold in the ledger, so the text is new.

### SV-072 · Volume and status by voice

**M · 60 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-023, SV-060, FW-027 · **Lane** Tools

**Own** `src/mikrobi/tools/robot/`, `addon/v1/reads.py`, `tests/sv_072/`

**Status** Implemented against the sim robot, see [evidence](evidence/SV-072.md). The check on the robot is open.

Change the volume and tell the battery when somebody says so, without the model and over protocol v1 as it is.

- **Accept** Plain Hungarian orders work in both directions, other sentences reach the model. The answer names the volume that the robot reports. A tale goes on afterwards. A robot without the tools gets a friendly answer.
- **Verify** A table of sentences without punctuation, lost and late answers, reconnect, and the C++ sim robot against the server.
- **Source** Own work. `contracts/tools/base` is the wire side.

### SV-074 · Volume orders as people really say them

**S · 45 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-072, SV-031 · **Lane** Tools

**Own** `src/mikrobi/tools/robot/`, `tests/sv_072/`

**Status** Implemented against the sim robot, see [evidence](evidence/SV-074.md). The check on the robot is open.

Understand half of the scale, reasons, complaints and polite forms, and go on with a tale in the same sentence.

- **Accept** "Fél hangerő" is 50 %. Remarks and sentences of a quiz, a tale or home control change nothing. The model never claims a change.
- **Verify** The sentence table of SV-072 in both directions, the whole server with a tale and a reconnect, and the C++ sim robot.
- **Source** Own work, after the review of SV-072.

### SV-075 · Everyday questions

**M · 70 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-032, SV-071, SV-074 · **Lane** Dialogue

**Own** `src/mikrobi/dialogue/turn/again.py`, `src/mikrobi/dialogue/prompt/today.py`, `src/mikrobi/tools/home/weather.py`, `tests/sv_075/`

**Status** Implemented with doubles, see [evidence](evidence/SV-075.md). A real Home Assistant, model and robot are open.

Say the last answer again, tell the date, the time and the weather, and end with a goodbye.

- **Accept** A repetition is word for word, asks no model and leaves no trace. The time is right over midnight and the clock change. No forecast is invented. A child's sentence in a tale or a quiz is not swallowed.
- **Verify** Sentence tables in both directions, cancel, reconnect, two households, and a fake Home Assistant that fails, hangs and is old.
- **Source** Own work. The documented Home Assistant REST API is the other side.

### SV-076 · Answer as fast with every feature on

**S · 45 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-053, SV-075 · **Lane** Dialogue

**Own** `tests/sv_076/`

**Status** Measured with doubles on the Mac, nothing had to be fixed, see [evidence](evidence/SV-076.md). The Raspberry Pi and a real model are open.

Measure what history, facts, notes, home control and weather add between the end of speech and the first sound.

- **Accept** Less than 20 ms of our own time per turn on the Mac. An ordinary question waits for no store and no home, and what changes from turn to turn stands after what does not.
- **Verify** A bench by hand with an empty store and one of a year, and a test that counts.
- **Source** Own work.

### SV-077 · Mend what a child notices of the W3 review

**M · 60 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-051, SV-071, SV-072, SV-075 · **Lane** Dialogue

**Own** `src/mikrobi/dialogue/`, `src/mikrobi/tools/`, `addon/v1/talk.py`, `addon/supervisor/spend.py`

**Status** Built and tested with doubles, see [evidence](evidence/SV-077.md). Not tried on a robot.

A resting model, a stop, two wishes in one sentence, a full store and a "Jöhet!" get the answer a child expects.

- **Accept** Only what needs the model is refused, and the day limit still holds. "Csend!" and "Stop!" end the listening politely and no conversation, but a game keeps its own words. A tale and the volume both happen. A full store is not called a fault of the home.
- **Verify** Sentence tables in both directions, whole-server turns at the limit, and seeded breaks.

### SV-078 · Clean up after the review of W3

**S · 50 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-051, SV-071, SV-076 · **Lane** Quality

**Own** `addon/v1/private.py`, `tests/sv_078/`

**Status** Implemented, see [evidence](evidence/SV-078.md). The changed image check has not run yet.

One reader for private files, faster and steadier test groups, documents that say what exists.

- **Accept** Every private file has one owner check. No fewer tests and no less coverage. A document names no part that is missing as present.
- **Verify** Refused owners, modes, links and sizes, both fragile tests under load and in another order.
- **Source** Own work.

### SV-079 · Make the language of the robot a setting

**Status** Done. Every Hungarian word of the server is in [the language pack](ARCHITECTURE.md#language-pack), except test data and the names of voices. The recognizer process always takes the default pack, so a second language has to send it the locale.

### SV-080 · English output of the tools and the add-on

**Status** Done for `tools/talk`, `addon/supervisor` and their tests. The words of the owner's page are in `addon/supervisor/texts.py`.

### SV-082 · Home, robot and spoken text in the language pack

**Status** Done: the devices, the weather, volume and battery, the segments of speech, the locale, the hints of the v1 adapter and the notices of the add-on. No sentence and no rule changed.

### SV-083 · End the speech by the situation

**Status** Part 1 is implemented and measured with simulated pauses, see [the table](HOLDS.md). Not tried with a real recognizer or robot. Part 2, taking an end back while the reply is prepared, is open.

### SV-091 · Games as pure rules

**M · 60 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-079 · **Lane** Dialogue

**Own** `src/mikrobi/play/`, `src/mikrobi/language/hu/play.py`, `tests/sv_091/`

**Status** Rules and answer check are built and tested with synthetic sentences, see [evidence](evidence/SV-091.md). Nothing in the dialogue uses them yet.

Tic-tac-toe, memory and guessing by clues as immutable states, and the check of an answer to a known question.

- **Accept** What is not clear never counts as a move or an answer. A right answer in other words is unsure, not wrong. A result is data without a sentence. No clock, storage, model or socket.
- **Verify** Sentence tables in both directions, a full game of each kind, every reachable position of tic-tac-toe, cost per check.
- **Source** `S/core/kids/games.py`, `S/core/kids/quiz.py`, `S/core/kids/listener.py`, `S/core/utils/humor.py`

### SV-032 · Apply allowlisted HA actions

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-025, SV-023 · **Lane** Tools

**Own** `src/mikrobi/tools/home/`

**Status** Implemented against a fake Home Assistant, see [evidence](evidence/SV-032.md). The owner's check with a real device is open.

Restore device-specific status, power, brightness and half-degree thermostat controls with bounds, phrase pairs and direct Hungarian results.

- **Accept** Unsupported targets, unsafe values and missing household denied. Already-on/off ambiguity asks for confirmation. No repeat mutation on reconnect or extra LLM for direct success.
- **Verify** Run synthetic HA service matrix, contradictory ASR, timeout and reconfirmation cases. Owner verifies a reversible action separately.
- **Source** `S/plugins_func/functions/home_control.py`, `S/plugins_func/functions/home_control_core.py`, `D/HA_CONTROL.md`

### SV-033 · Expose remote audio tuning

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-023, SV-026 · **Lane** Admin controls

**Own** `addon/supervisor/hearing.py`, `contracts/tools/tuning/`

**Status** Implemented against the sim robot, see [evidence](evidence/SV-033.md). The check on the robot is open.

Implement scoped read, bounds, write, revision, effective/pending readback and offline handling. Publish the typed v1 fixtures.

- **Accept** Stale and out-of-range edits rejected. A disconnected device never reports success. Reopen or reboot requirement visible.
- **Verify** Round-trip v1 using a simulated handler. FW-028 consumes these fixtures on the sim robot. PR-009 runs actual readback and restores the original profile.
- **Source** `S/core/admin/audio.py`, `S/tests/test_admin_audio.py`, `D/ADMIN_PANEL.md`

### SV-034 · Prove simultaneous household isolation

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-030, SV-031, SV-032, SV-033, SV-062, SV-064, FW-024, FW-026, FW-028, FW-015 · **Lane** Integration

**Own** `tests/integration/households/`, `addon/household/`

**Status** The part without device controls is tested with doubles in `tests/sv_034/`. The four faults that it found are repaired, see [evidence](evidence/SV-034.md).

Compose scoped services, quotas, tools and admin. Run every PR-009 journey on FW-064 clients with simulated controls, battery, tuning and playout. Exercise enrollment, admin, story and effects through scoped doubles, including failure, cancel and restart.

- **Accept** Zero cross-reads of dialogue, story, memory, voices, quotas, actions and admin data over 100 interleaved turns. Rejected sessions consume no provider slot.
- **Verify** Use distinct synthetic fixtures with same local record names, revocation mid-turn and a third denied principal.
- **Source** `S/core/households.py`, `S/tests/test_family_memory.py`, `S/tests/test_voiceid_integration.py`

## W4 · Peripherals, recovery and release preparation

### SV-035 · Serve spoken and displayed departures

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-023, SV-025 · **Lane** Transit

**Own** `src/mikrobi/transit/`, `contracts/tools/schedule/`

Port scoped HomeStop selection, follow-up, direct Hungarian results, line endpoint and structured filters on v1.

- **Accept** Spoken and displayed departures agree. Exclude cancelled/past rows. Use 20 s fresh and ≤90 s stale data. Unauthorized or empty clears line.
- **Verify** Replay route, outage, ambiguous follow-up and filter cases against a fixed clock, including scoped companion HTTPS tests.
- **Source** `S/plugins_func/functions/departures_core.py`, `S/core/api/departures_line_handler.py`, `S/tests/test_departures.py`

### SV-036 · Handle vision and photo requests

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-023, SV-025 · **Lane** Vision

**Own** `src/mikrobi/vision/`, `contracts/tools/camera/`

Authorize a single image per request, constrain size and lifetime, and bind the v1 JPEG grant to vision or bag purpose.

- **Accept** Allowed image yields a description or job. Wrong scope, reuse, timeout and oversize leave no file, persistent prompt or image log.
- **Verify** Use synthetic JPEG and delayed provider fixtures, inspect cleanup and pending state on cancel.
- **Source** `S/core/api/vision_handler.py`, `D/NOTES.md`

### SV-037 · Reconcile cloud bag state

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-023, SV-025, PR-016 · **Lane** Bag

**Own** `src/mikrobi/jobs/bag_catalog/`, `contracts/tools/bag/`

Adapt the existing bag API for claims, dimensions, names, catalog, leases, slot identities and desired/actual playlists.

- **Accept** Cross-household claim denied, stale conflicts resolved, reserved slots excluded and latest resource readback checked. No assumptions about planned cloud storage.
- **Verify** Replay two bags and competing clients with a stub cloud and compare against documented lease behavior.
- **Source** `D/BAG_CLOUD_PLAN.md`, `B/bag_magic.cc`, `B/bag_manager.cc`

### SV-038 · Run durable magic jobs

**L · 60 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-037, SV-036 · **Lane** Bag

**Own** `src/mikrobi/jobs/magic/`

Implement durable text/photo generation, progress, failure and cancellation. Publish authorized ready asset references to SV-059. Deduplicate paid requests and callbacks.

- **Accept** One active generation per device. Retry/restart does not pay twice. Unknown charge or job outcome stops automatic retry until reconciled.
- **Verify** Inject lost callbacks, expired grants, restart at each paid provider checkpoint and provider cancellation.
- **Source** `B/bag_magic.cc`, `D/NOTES.md`, `D/BAG_CLOUD_PLAN.md`

### SV-059 · Dispatch durable bag delivery and reconcile device readback

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-038, SV-037, PR-016 · **Lane** Bag delivery

**Own** `src/mikrobi/jobs/delivery/`, `contracts/tools/bag_delivery/`

Split asset authorization, durable handoff and BLE checkpoint reconciliation from generation. Publish the exact asset and progress fixtures FW-035 consumes.

- **Accept** Reject wrong-scope, expired or changed asset. Duplicate delivery revision causes no second write or notification. Mark done once only after the actual expected resource and playlist are read back.
- **Verify** Simulate lost ACK, resumed download, unknown physical state and repeated terminal events. Prove matching device fixtures in FW-037.
- **Source** B/bag_magic.cc, D/BAG_CLOUD_PLAN.md.

### SV-039 · Announce only when eligible

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-035, SV-021, SV-025, SV-059 · **Lane** Transit

**Own** `src/mikrobi/jobs/notify/`

Unify one-shot transit and bag completion without stealing an active turn. Apply quiet hours, deduplication and expiry.

- **Accept** No speech over a user turn. Busy transit minute expires. Deferred job completion plays once and returns to idle. The v1 notice drains without reopening capture.
- **Verify** Run clock, quiet boundary, delayed job and duplicate notification fixtures with a fresh and a warm socket.
- **Source** `S/core/handle/textHandler/listenMessageHandler.py`, `S/tests/test_proactive.py`, `D/display-eyes/STATUS_UX_SPEC.md`

### SV-040 · Expose scoped activity in admin

**M · 25 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-038, SV-032, SV-026 · **Lane** Admin

**Own** `src/mikrobi/admin/activity/`

Restore device tool audit, bag status and pending jobs, memory/archive health and failed-operation visibility in private ingress.

- **Accept** Operator can distinguish queued, uploading, completed, denied and uncertain effects. No sensitive request data shown.
- **Verify** Test authorized and cross-household views with synthetic timelines and ingress denial.
- **Source** `S/core/admin/services.py`, `D/ADMIN_PANEL.md`

### SV-041 · Isolate demo admission

**M · 35 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-004, SV-005, SV-003, PR-005, SV-050 · **Lane** Demo

**Own** `src/mikrobi/demo/admission/`, `addon/demo/`

Implement separate v1 demo mint and WSS routes, challenge, origin policy, expiring single-use admission, concurrency and spend ceilings. Keep disabled by default.

- **Accept** Wrong origin, replay, timeout, malformed selector or exhausted budget cannot reach robots, providers or private storage.
- **Verify** Use headless HTTP/WSS clients with fake verification and clock. Inspect demo process permissions and routes.
- **Source** `W/core/demo/admission.py`, `W/core/demo/budget.py`, `W/tests/test_demo_admission.py`

### SV-042 · Deliver anonymous demo turns

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-041, SV-015, SV-016, SV-063, SV-064 · **Lane** Demo

**Own** `src/mikrobi/demo/session/`, `tests/integration/demo/`

Implement ephemeral demo sessions, separate providers, hard limits and the common v1 voice profile for the web client. No public activation during tests.

- **Accept** No household tools, archives, durable context or identifiers. Actual 20/40/60 ms packet durations match each accepted offer. Demo shutdown frees slots.
- **Verify** Replay a headless client, prompt for private operations, decode actual chunks and compare concurrent robot response. Provide the one-demo scenario to the SV-064 nightly job.
- **Source** `W/core/demo/session.py`, `W/core/demo/providers.py`, `W/tests/test_demo_privacy.py`, PR-005 denial vectors

### SV-056 · Deliver the isolated web demo entry and controls

**M · 45 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-042 · **Lane** Demo UI

**Own** `src/mikrobi/demo/web/`, `tests/ui/demo/`

Implement the public landing and start/stop, microphone permission, playback, timeout and quota states against the isolated demo routes. Keep release activation owner-controlled.

- **Accept** Asset/UI state tests cover start, permission denial, cancellation, expired admission and end. Bundle and routes use demo-only APIs. Zero calls to robot, admin, household storage or tools.
- **Verify** Run static DOM and synthetic audio API tests plus headless HTTP/WSS end-to-end replay. Reserve any public activation for a separate approved operation.
- **Source** D/WEBSITE.md and W/core/demo/.

### SV-043 · Publish controlled update manifests

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-019, SV-005, PR-016 · **Lane** Release

**Own** `src/mikrobi/releases/`, `contracts/release/`

Implement per-device, owner-selected release and artifact retrieval for exact board, size, digest and reader compatibility. Separate activation from staging.

- **Accept** No unsolicited offer, alternate filename, wrong board or unapproved downgrade. Publish exact layout/bootloader/app/pack/store compatibility and declared resume/range policy. Previous approved manifests remain available.
- **Verify** Run range, interrupted fetch, changed metadata and revoked-device tests using synthetic images.
- **Source** `S/core/api/ota_handler.py`, `B/partitions.csv`

### SV-044 · Rehearse forward data migration

**L · 55 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-025, SV-027, SV-060 · **Lane** Storage

**Own** `tools/migrate/forward/`

Build core version-aware import runner and adapters for scoped history, digests and family records with dry-run, progress and atomic commits. SV-057 owns jobs, voices and device preferences.

- **Accept** Dry run is read-only. Repeated staged imports have identical aggregate counts and no orphaned or mis-scoped records. Unsupported formats block cutover.
- **Verify** Use synthetic legacy stores, corrupted rows and interrupted checkpoints. Reconcile only aggregate totals against authorized staging.
- **Source** `S/core/utils/history_store.py`, `S/core/voiceid/store.py`, `D/ADMIN_PANEL.md`

### SV-057 · Migrate job checkpoints, voice references and release preferences

**L · 55 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-044, SV-055, SV-059 · **Lane** Import adapters

**Own** `tools/migrate/optional/`

Split optional/stateful adapters from the core import. Reconcile scoped voice archive references, device preferences and cloud/BLE checkpoints with existing external state and tombstones.

- **Accept** Dry run is read-only. Repeated import preserves aggregate counts and never triggers effects. Unknown identities, dangling media references, unsupported schema and unresolved checkpoints block switch.
- **Verify** Use synthetic references, restart mid-import and verify reverse handoff in SV-045. Owners keep actual state local.
- **Source** D/VOICEPRINT.md, D/BAG_CLOUD_PLAN.md, D/ADMIN_PANEL.md.

### SV-045 · Make data rollback loss-aware

**L · 60 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-044, SV-057 · **Lane** Storage

**Own** `tools/migrate/reverse/`

Drain writers, fence side effects, snapshot cutover boundary and reverse compatible deltas including deletion markers. Quarantine unrepresentable state for reconciliation. Provide a dry-run reconciliation report.

- **Accept** Rollback never resurrects deletions or repeats jobs. Aggregate counts match. An ambiguous conflict prevents enabling a second writer.
- **Verify** Run a synthetic write, delete, enroll, cancel and failed-cutover cycle. Compare after reverse and re-forward.
- **Source** New migration workflow, `S/core/utils/history_store.py`

### SV-046 · Stress simultaneous users and overload

**L · 55 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-034, SV-042, SV-040, SV-064, SV-056 · **Lane** Performance

**Own** `tests/load/`

Use FW-064 to drive N headless robots against the server with a separate v1 web demo client. Reuse the SV-064 nightly demo scenario for release load. Exercise idle and concurrent speech, stalled consumers, demo admission, provider hangs and reconnect churn within simulated quotas.

- **Accept** Four connected robot principals, two active turns across two households and one active demo fit all queue and worker caps. A 100-cycle run returns workers to baseline, event-loop lag p95 ≤20 ms and warmed RSS growth ≤10%. Zero scope leaks. Deny excess demo first.
- **Verify** Run bounded load with provider doubles and instrumented workers. Supply replay to PR-011 for Pi confirmation.
- **Source** `S/tests/test_turn_timing.py`, SV-064 isolation scenarios

### SV-047 · Package and drain a release candidate

**M · 40 min** · **SIM-only** · **Bench** 0 min · **Owner** 0 min · **Calendar** 0 min

**Needs** SV-043, SV-045, SV-046, SV-049, SV-051, FW-039 · **Lane** Release

**Own** `addon/release/`, `tests/integration/release/`

Pin the standalone image, health checks, private ingress, quotas, recovery artifacts and drain order. Confirm dependencies and route ownership. Dry-run the complete qualification and recovery scripts against doubles, including abort, HA and demo denial, and compare expected numeric reports.

- **Accept** Clean locked ARM64 package of record passes native imports, startup, private ingress isolation, drain/restart and ownership checks. Verify licenses/provenance and prior digest retention. No old runtime dependency or active callback after shutdown.
- **Verify** Rebuild from lock, inspect package and notices, start with synthetic data, exercise draining live sockets and restarting.
- **Source** `H/ha-addons/ai_robot_server/Dockerfile`, `D/SERVER_FORK.md`

### PR-018 · Prove Cloudflare, Supervisor and ingress recovery

**M · 30 min** · **SIM-only** · **Bench** 0 min · **Owner** 20 min · **Calendar** 45 min Pi

**Needs** SV-047, SV-050, SV-051, PR-024, FW-037 · **Lane** Pi recovery · owner-controlled live check

**Own** `tests/evidence/w4-route/`

Stage isolated current/prior add-on and test tunnel bundles on the Pi. Use the sim client only. Test authenticated native WSS and companion HTTPS, cover demo according to approved exposure, drain and reverse the candidate route and Supervisor restart without touching production.

- **Accept** All route probes match the allowlist. Zero leaked public admin or wrong-origin requests. Prior approved route and artifacts restore, other clients unaffected, and post-restart synthetic data readable.
- **Verify** Headless checks through actual approved topology, compare old/new route counters and prove route undo before full recovery rehearsal.
- **Source** D/PI_MIGRATION.md, SV-050 routing matrix.

## W5 · Device selection and parity

### PR-003 · Complete the frozen A comparisons before scoring C

**L · 60 min** · **BENCH-required** · **Bench** 240 min · **Operator** 60 min · **Unattended** 180 min · **Owner** 30 min · **Calendar** ≥60 min negatives within bench if missing

**Needs** PR-002, PR-020, FW-003, FW-044, SV-003, FW-069, FW-039, PR-018 · **Exclusive** bench

**Own** `tests/evidence/m0/`

Use the read-only start of B2 on restored, unchanged A for the locked gaps only. No baseline flash. Confirm identities, settings compatibility, an ordinary turn and collector overhead. Append matched evidence without replacing the W2 snapshot.

- **Accept** Require the full [M0 cohorts](MIGRATION.md#evidence-and-cohorts) including ten resets per network case, 100 safe cycles, ≥1 h negatives, real BLE occupancy, boot, wake, acoustic and quality blocks. Keep different historical states separate and unavailable fields explicit. Missing required evidence stops comparison.
- **Verify** Use existing filtered counters only, independent pickup, FW-044 windows where observable and PR-002 joins. Repeat one cohort without the collector. Check the historical 801 ms boundary. Freeze before any B2 candidate write.
- **Source** `D/OWN_STACK_ASSESSMENT.md` lines 477–504, `D/NOTES.md`

### PR-019 · Select the short-turn model and audition local acknowledgement

**M · 45 min** · **BENCH-required** · **Bench** 90 min · **Operator** 30 min · **Unattended** 60 min · **Owner** 30 min · **Calendar** 0 min

**Needs** FW-023, FW-056, FW-051, SV-053, PR-017 · **Exclusive** bench

**Own** `tests/evidence/w5-reply/`

Use the SV-053 shortlist screened before B2. Run the best qualified short-turn endpoint/model/TTS variants against the native pilot using approved provider budget and Hungarian corpus. Select a configuration with a separately measured local heard-you cue.

- **Accept** Two matched ≥20-attempt warm automatic short non-tool blocks achieve speech end → audible answer ≤1.5 s median and ≤2.5 s p95 with zero unplanned turn failures or new onset/split failures. Document quality and cost approval. Visual cue ≤100 ms from authoritative endpoint receipt and excluded from answer timing.
- **Verify** Use same-clock acoustic pickup, qualify source model and track stage deltas. Keep ordinary replies and fast/direct replies labeled, with a fixed eligible mix agreed before runs.
- **Source** D/OWN_STACK_ASSESSMENT.md speech timing budget, server scorecard.

### PR-008 · Qualify native voice and the listening win

**M · 40 min** · **BENCH-required** · **Bench** 60 min · **Operator** 30 min · **Unattended** 30 min · **Owner** 20 min · **Calendar** 0 min

**Needs** PR-019, FW-023, SV-063, PR-003 · **Exclusive** bench

**Own** `tests/evidence/w5-voice/`

Compare the original pair A with the T25S candidate, then compare v1 20/60 ms and visual resume within that candidate. Change one variable at a time and select the release media profile.

- **Accept** Scorecard wake → visual ≤50 ms, warm wake → first write ≤100 ms (p95 <200 ms), listen-resume → first ordinary write ≤100 ms, and tail → clean capture ≤100 ms medians. Short warm answer ≤1.5 s median and ≤2.5 s p95. Require ≤100 ms maximum local abort at both ends. Zero new clips, lost packets or self-triggers. Publish all denominators and deltas.
- **Verify** Use matched 20-turn cohorts, independent pickup, server receive counters, controlled jitter, disconnects and ten button cancels.
- **Source** `D/OWN_STACK_ASSESSMENT.md` lines 477–541, `D/NOTES.md`

### PR-009 · Accept household conversations

**M · 35 min** · **BENCH-required** · **Bench** 75 min · **Operator** 60 min · **Unattended** 15 min · **Owner** 40 min · **Calendar** 0 min

**Needs** PR-008, SV-034, FW-029 · **Exclusive** bench

**Own** `tests/evidence/w5-household/`

Check eyes, cues, tuning, battery, admin, story, voice, HA and independent households on the native pair. Use synthetic data except for approved owner checks.

- **Accept** Every W3 household journey has success and denial/failure evidence. Zero cross-scope speaker, admin or tool outcomes. FW-029 audio and heap floors hold with full UI, and initial test state is restored.
- **Verify** Run an owner-observed story, enrollment/forget trial, denied admin request, five wake/resume pairs, battery and tuning readback, and a reversible HA action. Repeat matched speech.
- **Source** `D/ADMIN_PANEL.md`, `D/VOICEPRINT.md`, `D/HA_CONTROL.md`

### PR-010 · Close the peripheral and demo checklist

**M · 35 min** · **BENCH-required** · **Bench** 90 min · **Operator** 90 min · **Unattended** 0 min · **Owner** 65 min · **Calendar** 0 min

**Needs** PR-009, FW-037, FW-052, SV-040, SV-056, SV-043 · **Exclusive** bench

**Own** `tests/evidence/w5-peripherals/`

Confirm FW-037 journeys with real camera, QR, bag, cloud delivery and transit under supervision. Pair each success with timeout, denial or interruption. Use the isolated demo alongside robot traffic.

- **Accept** Ten wakes during optional work without reset or silent loss. Require all leases back, real bag readback, restored network and settings, matching spoken/display results, FW-052 floors and demo audio, UI, denial and budget evidence. Keep release and recovery open for W6.
- **Verify** Check interrupted delivery, ledger and BLE readback, expiry during voice, QR and vision recovery and demo denial during a turn. Require zero duplicate effects.
- **Source** `D/BAG_CLOUD_PLAN.md`, `D/WEBSITE.md`, `D/MENETREND_PROACTIVE_SERVER.md`

## W6 · Release qualification and rescue

### PR-025 · Prove the archived legacy binary can restore service

**M · 20 min** · **BENCH-required** · **Bench** 45 min · **Operator** 45 min · **Unattended** 0 min · **Owner** 15 min · **Calendar** 0 min

**Needs** PR-010, FW-045, FW-047, FW-039 · **Exclusive** bench

**Own** `tests/evidence/w6-archive/`

With an approved recovery operator stage the archived legacy binary in the inactive slot from a confirmed native pilot. Verify local boot, original resources, provisioning and an ordinary reply on the matching legacy service before risking the last resident fallback.

- **Accept** Check the archived artifact against the identified build, preserve a valid app, validate readback and recover a known-good turn. No production service or route change. A missing or unsuitable archive blocks FW-040.
- **Verify** Time the return, verify local re-entry to the pilot and check the same preflight in both directions. PR-012 repeats full rescue including add-on restart with staged state.
- **Source** [Slot and data recovery](MIGRATION.md#slot-and-data-recovery).

### PR-011 · Qualify the Pi and tunnel

**M · 35 min** · **BENCH-required** · **Bench** 90 min · **Operator** 15 min · **Unattended** 75 min · **Owner** 15 min · **Calendar** 0 min

**Needs** PR-018, SV-046, SV-047, FW-042 · **Exclusive** bench

**Own** `tests/evidence/w6-load/`

With owner run isolated mixed load on the Pi and a real robot through the tunnel. Keep expensive providers capped.

- **Accept** N=4 connected robots including one T25S and three headless FW-064 peers, two active turns across two households and one active demo. Honor SV-046 limits. Mixed robot p95 ≤110% of isolated p95, HA remains inside the agreed M0 health envelope. Label doubled providers and actual paid cases separately.
- **Verify** Use SV-046 harness, real board spot checks, simultaneous cancel and rate-limit tests. Compare before and after restoring idle load.
- **Source** `D/PI_MIGRATION.md` for topology history, SV-046 replay matrix

### PR-027 · Repeat device and feature gates on the release pair

**M · 45 min** · **BENCH-required** · **Bench** 150 min · **Operator** 60 min · **Unattended** 90 min · **Owner** 45 min · **Calendar** ≥60 min within bench

**Needs** PR-011, FW-042, PR-010 · **Exclusive** bench

**Own** `tests/evidence/w6-parity/`

Use the conformance, golden and isolation reruns completed before B4 for the exact frozen pair. Reuse matching release counters with identical revisions and conditions. Recheck both wake models with ≥1 h negatives, core load, BLE handoff, device controls and the remaining household and optional journeys.

- **Accept** Every behavior has release evidence with success and failure handling. Zero cross-scope access, audio loss or duplicate effects. Include boot, contiguous DMA, settings, asset readers, radio and power. Rebook any missing or changed cohort.
- **Verify** Join FW-041/FW-042, PR-009/PR-010 and current evidence by build and scenario. PR-022 covers the acoustic and abort blocks. Compare to the frozen M0 set.
- **Source** Both scorecards and [parity checklist](MIGRATION.md#parity-checklist).

### PR-022 · Recheck release acoustics and abort across the full pair

**M · 45 min** · **BENCH-required** · **Bench** 120 min · **Operator** 30 min · **Unattended** 90 min · **Owner** 25 min · **Calendar** 0 min

**Needs** PR-011, FW-042, SV-054, PR-019, PR-027 · **Exclusive** bench

**Own** `tests/evidence/w6-voice/`

Repeat device latency, provider choice, acoustic answer and blocked-stage abort checks on the final release candidate under isolated and mixed-load conditions.

- **Accept** All firmware timing/audio gates and server answer, abort and timing rows pass. Count failed attempts, separate cue from answer, verify no local work by 100 ms and record observable vendor stop evidence.
- **Verify** Replay frozen short-turn blocks and cancellation matrix with delayed providers, wrong epoch and blocked writers. Publish denominators and deltas for PR-012.
- **Source** Both scorecards and MIGRATION clock rules.

### PR-012 · Rehearse complete cutover and undo

**M · 45 min** · **BENCH-required** · **Bench** 120 min · **Operator** 120 min · **Unattended** 0 min · **Owner** 30 min · **Calendar** 0 min

**Needs** PR-022, PR-018, FW-053, SV-047, PR-025 · **Exclusive** bench

**Own** `tests/evidence/w6-recovery/`

Rehearse both Mikrobi installs, service handover, backward data reconciliation and undo with staged state and isolated routes. Keep production untouched. Test loss of the server during boot.

- **Accept** Both returns take ≤30 min each including a successful turn and consistent state. First restore the prior native pair. Then, from two native slots, re-flash the archived legacy binary and restart the isolated copy of its matching add-on. No double writers, lost committed state, stale jobs or credential loss. Record all pre-cutover gates on the release pair and leave only daily acceptance open. Return the board to A.
- **Verify** Follow MIGRATION including return after both slots hold Mikrobi builds. Compare aggregate counts, physical wake and delayed callbacks.
- **Source** New integrated rehearsal, `D/OWN_STACK_ASSESSMENT.md` lines 1240–1245

## W7 · Cutover, daily use and acceptance

### PR-013 · Start a reversible household canary

**M · 30 min** · **BENCH-required** · **Bench** 105 min · **Operator** 105 min · **Unattended** 0 min · **Owner** 30 min · **Calendar** 0 min

**Needs** PR-012 · **Exclusive** bench

**Own** `tests/evidence/w7-start/`

After owner approval drain and freeze writes, reconcile state and flash the two qualified Mikrobi images one at a time with validation between writes. Switch to the matching add-on, production route and sole writer. Start PR-026 after a successful turn.

- **Accept** Verify both app versions, a real v1 turn, admin, an eligible household tool and the archived rescue inventory. No dependency on legacy runtime. Rollback triggers and operator acknowledged.
- **Verify** Execute cutover checklist, compare aggregate counts, verify route and record first successful daily turn. Stop on any red line.
- **Source** New operational procedure from MIGRATION

### PR-026 · Observe real daily use after cutover

**S · 10 min** · **BENCH-required** · **Bench** 0 min · **Owner** 30 min · **Calendar** ≥72 h if approved, otherwise ≥168 h

**Needs** PR-013 · **Lane** Daily use

**Own** `tests/evidence/w7-soak/`

Use the owner-selected [observation rule](MIGRATION.md#daily-use-rule) on the unchanged build pair. Collect numeric daily outcomes and a brief owner review. Include normal idle, reconnect and the required journeys.

- **Accept** Meet both traffic and elapsed-time thresholds with no unexplained reset, rollback, private exposure, duplicate effect or unresolved incident. Extend sparse traffic and restart after a material fix.
- **Verify** Check day boundaries against the start marker and compare attempts, completions, failures and owner observations. Exclude synthetic and bench turns.
- **Source** Daily-use scorecard and PR-013 cutover record.

### SV-048 · Review the production observation window

**S · 15 min** · **SIM-only** · **Bench** 0 min · **Owner** 5 min · **Calendar** 0 min

**Needs** PR-026 · **Lane** Operations

**Own** `tests/evidence/service/`

After PR-026 summarize aggregate traffic by v1 client class, provider tails, event-loop lag, restarts, storage health, job consistency and demo isolation.

- **Accept** Owner-selected duration and traffic verified. No lost writes, cross-scope access, unexplained fallback, outstanding callbacks or unexplained resource growth. Close applicable scorecard evidence and classify every incident.
- **Verify** Compare numeric admission, timing and job summaries to trial runs. Verify the last recovery point and sustained HA health.
- **Source** `S/core/utils/device_status.py`, `D/ADMIN_PANEL.md`

### PR-014 · Assess daily-use acceptance

**M · 20 min** · **BENCH-required** · **Bench** 60 min · **Operator** 60 min · **Unattended** 0 min · **Owner** 30 min · **Calendar** 0 min

**Needs** FW-043, SV-048 · **Exclusive** bench

**Own** `tests/evidence/w7-review/`

After the chosen daily window reconcile household experience, parity, release measurements, incidents and matched legacy deltas.

- **Accept** Both scorecards, all required parity journeys, absolute and relative gates and minimum traffic pass. Owner accepts daily use or canary returns to last good pair.
- **Verify** Check the access denials replayed offline before B6. Repeat short-turn acoustic and recovery checks, then verify a final native turn, private admin and authorized demo isolation. Compare M0/W5/W6/daily results and review anonymized counts with owner.
- **Source** New sign-off based on MIGRATION
