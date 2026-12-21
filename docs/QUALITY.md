# Server code quality

The server earns 10/10 when every required code gate passes and the release pair has evidence for every applicable [server and end-to-end scorecard](SCORECARD.md) row. Apply these rules as the build targets and harnesses land. An unavailable check stays open and blocks any promotion that requires it.

## Contracts before implementation

PR-005 freezes the Mikrobi v1 document and voice vectors. PR-028 publishes a versioned machine-readable contract with JSON Schema Draft 2020-12 for bounded control objects and a declarative binary layout for offsets, widths, byte order, limits and directions. PR-016 owns companion-service schemas and fixtures. Pin the schema, vector revision and digest on both builds. Validate generated or hand-written Python and C++ bindings against the same schema. Keep independently checked expected bytes and denial fixtures. Exercise negotiated limits, ordering and other stateful constraints with executable conformance scenarios. Reject unsupported versions explicitly. [Protocol](PROTOCOL.md) · [Work breakdown](TASKS.md)

Freeze module dependencies, adapter interfaces and the shared firmware HAL at each wave boundary. The session owner controls transitions, cancellation and writes. Provider, persistence and HA adapters implement bounded interfaces. Demo and household scopes stay isolated. Changes to frozen wire, HAL or module boundaries require an explicit contract-change task with affected owners, revised interfaces and failure vectors, revision and compatibility decisions, and an undo procedure. Land the approved contract and checks before consumer code. [Server architecture](ARCHITECTURE.md) · [Firmware architecture](../../mikrobi-firmware/docs/ARCHITECTURE.md#one-core-two-targets)

## Required CI on every commit

Run pinned tools from the locked environment on every proposed integration commit and on the integrated revision. SV-049 owns the workflow. Use repository-local synthetic data and doubles for paid providers, HA effects, cloud jobs and storage. Restrict integration traffic to loopback. Archive allowlisted results with tool, build and fixture revisions.

| Gate | Tools and pass criteria |
|---|---|
| Style, typing and buildability | Run `ruff check .`, `ruff format --check .`, `python -m mypy --strict src` and `python -m compileall -q src`. Zero violations or errors. Enforce the import graph and reject authored production files over 600 physical lines. |
| Tests and coverage | Run `python -m pytest -q` with pytest-cov and branch measurement enabled (`--cov=mikrobi --cov-branch`). Report coverage.py JSON and check statement and branch counts separately. Require ≥85% statement coverage across authored `src/mikrobi/` and ≥90% branch coverage separately for the session transition and abort/fencing modules listed in the pinned coverage config. No empty or missing denominator once those modules exist. Require zero failing tests and intentional timeout, cancellation, redaction, household isolation and demo denial cases. |
| Framing and state properties | Run Hypothesis via pytest for at least 200 examples per property, including stateful event sequences. Check encode/decode equivalence, malformed length rejection, legal transitions, cancellation fencing, bounded queues and return of resources. Retain minimized synthetic failures as regression cases. |
| Interoperability and media | PR-017 runs independent Python/C++ encoders and decoders in both directions. Require all positive and negative vectors, schema and binding consistency, the headless two-turn dialogue, golden sample and event counts and zero stale output or robot/sim/demo crossover. |
| Small fleet | SV-064 runs two actual C++ sim robots from separate synthetic households on every commit. Overlap two turns and exercise a stalled or replaced peer. Require zero scope leaks or stale output, all queue and worker caps honored and resources returned to baseline. |
| ARM64 package | Once the package exists, build from the locked inputs and smoke-test native imports, startup, private ingress isolation, drain and restart with synthetic state. Require zero import and smoke failures, intact state, image provenance and a complete dependency and license manifest. [SV-051 and SV-047](TASKS.md) |

Run the full fleet nightly from W1. Use the same harness with N=4, at least two households, two overlapping robot turns, an excess peer and 100 churn cycles. Add one active demo when SV-042 lands. Require zero scope leaks or stale output, zero work charged to denied clients, all caps honored, workers back at baseline, event-loop lag p95 ≤20 ms, warmed RSS growth ≤10% and loaded robot p95 ≤110% of isolated p95 on the same runner. Record runner saturation and denominators. A failed or missing required nightly blocks release until a clean rerun. The approved Pi run separately qualifies HA headroom and the real release pair. [Server scorecard](SCORECARD.md)

## Review and conventions

- Every task diff, including its acceptance tests, needs approval from a different model than the author. Record both model identifiers, the reviewed revision, findings and resolutions. A different session of the same model does not qualify. Review material revisions again.
- Land acceptance tests with the behavior they check. For each changed critical path in framing, session or abort handling, scope checks or durable effects, use mutation testing or deliberately break the behavior in an isolated worktree. Record that the named test goes red for the intended reason and returns to green after restoring production behavior. A build or import failure does not demonstrate an acceptance assertion.
- Use one integration branch, `main`, and short-lived task branches. Keep each authorized commit small and scoped to one task. Reserve the task's paths and reference interfaces before edits. Follow [agent rules](../AGENTS.md) for commit and push authorization.
- Cap authored production files at 600 physical lines. Aim for functions under 40 physical lines and split around a distinct responsibility when that improves clarity. Explain longer functions in review. Remove dead code, unused dependencies and obsolete paths. Every TODO needs an active task ID.
- Use SV-003's reviewed dependency and license allow-list. Record the pinned version or digest, provenance, applicable SPDX license expression or exact terms, notice and distribution obligations for each direct and transitive dependency, native library, tool, model and asset. CI fails on unlisted versions, licenses or missing notices. Review exceptions before use. [Architecture](ARCHITECTURE.md#source-and-release-policy)

## Release regression gate

Store the approved numeric bench results per release with paired firmware and server revisions, image digest, contract and fixtures, scenario, denominator, failures, p50, nearest-rank p95, p99, maximum and matched frozen-baseline deltas. Separate cold, warm, tool, greeting and automatic-resume cohorts. Join server phases to device and acoustic results using opaque test IDs. Label estimates and unavailable observations. Include loaded Pi and HA results, cancellation and the firmware's owner-run mixed soak, FreeRTOS trace and OTA recovery evidence. Keep bench evidence distinct from offline results. [Measurement contract](MIGRATION.md#measurement-contract) · [Firmware quality](../../mikrobi-firmware/docs/QUALITY.md)

Any regression on a matched scorecard measure, any absolute gate failure or any missing required evidence blocks release. Rerun affected checks after a fix and preserve previous results. [Server scorecard](SCORECARD.md)

## Cleanup every two waves

Reserve a dedicated joint review session before closing W1, W3, W5 and W7. Check for duplicate logic, unnecessary abstractions, dead paths and stale TODOs. Compare imports, adapter contracts, cancellation and storage ownership and household/demo boundaries with the frozen architecture. Recheck coverage gaps, negative tests, dependency pins, licenses and notices. Rerun affected gates after cleanup and open scoped follow-up or contract-change tasks for findings that need separate work. [Joint schedule](SCHEDULE.md#quality-cleanup-sessions)

## Task definition of done

1. Record the task ID, prerequisites, owned paths, build/contract revisions and any approved contract change.
2. Land acceptance tests with the change, including applicable failure, cancellation and isolation cases. Provide deliberate-break or mutation evidence for changed critical paths.
3. Pass every applicable CI gate and obtain different-model approval on the reviewed diff. Link allowlisted results and list commands run.
4. Record affected licenses and notices, applicable bench and scorecard results with baseline deltas, and the tested undo procedure. Identify any later-wave evidence with its task and keep the gate open. Close the task only when its own acceptance criteria pass.
