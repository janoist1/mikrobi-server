# Working on Mikrobi server

## Scope and permissions

- Write all engineering work in English, including documentation, comments, identifiers, tests, diagnostics and commits. Hungarian speech, localized UI and language fixtures are product data. Use approved synthetic examples.
- Take one task from [the work breakdown](docs/TASKS.md). Check its prerequisites, reserve its paths and record the interface revision. Keep edits in this repository. Leave the legacy trees, other sessions' changes and the sibling repository alone. Coordinate cross-repository changes through the shared PR owner before changing a contract.
- Never print, copy, commit or paste secrets, private configuration, household values, NVS or Wi-Fi data, auth material, raw logs, recordings, transcripts, photos or biometric data. Use synthetic fixtures, owner-managed runtime injection and an allowlist of numeric measurements. Redact before output. Disable payload and header dumps. Ignore rules are a backstop.
- No flashing, OTA, boot selection, erasure, deployment, route switch, service restart, production migration or live side effect without explicit owner approval for that operation. Agree on the target, previous version, recovery procedure and exclusive operator first. A plan or previous experiment grants no rollout authority. Never launch a browser for this work. Never ingest private robot-mic clips into the repo or shared CI. Any cleared in-place comparison is owner-run and exports approved aggregate numbers only.
- Commit only when asked. Use Conventional Commits with a scope, task ID and imperative subject, for example `test(media): SV-020 add short-frame vectors`. Keep changes and notices reviewable per task. Never push unless requested.

## Implementation gates

Apply the [quality gates and task definition of done](docs/QUALITY.md) when implementing or reviewing a task.

The gate smoke package is available. Implement feature tasks when requested. Use the [wave schedule](docs/SCHEDULE.md) and task mode. Budget AI effort separately from bench, owner and calendar time. Start with the host conversation. Only the owner may operate an approved live window. Keep production on the original pair through pre-cutover qualification. The gates below apply when their targets exist. Use the [server and end-to-end scorecard](docs/SCORECARD.md) for release acceptance.

1. Use the locked Python environment and repository-local test data. Run `tools/ci.sh` for formatting, lint, typing, compileall and isolated pytest. Mock paid providers, HA effects, cloud jobs and storage by default. Include timeout, cancellation, redaction, household isolation and demo denial cases.
2. For wire changes, update [PROTOCOL](docs/PROTOCOL.md) and shared positive and negative vectors first. Run Python/C++ v1 conformance in both directions, the headless sim dialogue, golden audio checks, robot/sim/demo crossover denials and N-client isolation. Reject unsupported versions explicitly. No prior-protocol path.
3. Build the isolated ARM64 add-on image for package or dependency changes. Smoke-test native imports, startup, private ingress isolation, drain and restart with synthetic state. Verify dependency licenses and image provenance. Keep persistent state outside the image. Never use a production hot patch as a release.
4. The owner coordinates any live Pi, tunnel, paid service or household test. Establish the fallback and sole writer before starting. Rehearse archived firmware re-flash, matching legacy add-on restart and state reconciliation on isolated infrastructure before cutover. Use [MIGRATION](docs/MIGRATION.md#measurement-contract) to record monotonic receive, decode, endpoint, ASR, reply, synthesis, send, event-loop lag, queue age, process memory, worker occupancy and cancellation. Match device markers by opaque test IDs. Server send time cannot establish audible onset.

## Run the local gates

- Run `tools/ci.sh` from the repository root before handoff. Run `tools/ci.sh --fast` for size, import boundaries, Ruff and dependency notices. On a new clone, install the tools listed in the [README](README.md#run-the-quality-gates).
- To enable the optional pre-commit hook, run `git config --local core.hooksPath .githooks`. It rejects partially staged paths before checking the working tree. Run the full gate before review.
- Use [gate proof and limits](docs/quality/GATE_PROOF.md) when declaring import edges, approving dependencies or registering real coverage targets.

Report the revision, scenario, denominator, failures, p50, nearest-rank p95, p99, maximum and delta from the frozen baseline. Keep cold, warm, tool, greeting and automatic-resume results separate. Label estimates and unavailable observations. Include commands actually run, outstanding gates, affected licenses and the undo procedure in handoff. A skipped gate stays open.
