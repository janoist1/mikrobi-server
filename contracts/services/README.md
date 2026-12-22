# PR-016 · services-v1.0-rc7

Use [Device services](../../docs/PROTOCOL.md#device-services) and the numbered
[lifecycle](lifecycle.md) together. Only synthetic examples are present. No
capability is enabled here.

## Consumption

Run `python -m tools.schema check` at the repository root for pins, metadata,
shape outcomes and nested messages. Run `python -m pytest -q tests/pr_016`
for the state and HTTP decisions. Each endpoint must pin both locks and
replay all applicable cases with its own implementation before advertising
a capability. PR-017 owns bidirectional verification.

The [catalog](catalog.json) keys identify schemas. D means device and S means
server. A sender list is exhaustive. The byte bound covers one encoded object.
Timeouts are total local budgets in milliseconds. Use the smaller of the
listed ceiling and the call's remaining TTL, including for its result.
For one-way messages the timeout limits processing, with no reply timer.

- For the six WSS controls, validate the original bytes per ENV and select
  the sender and matching message definition in the [voice schema](../schema/control.schema.json).
  Apply the catalog capability from the negotiated set. For notify, select
  by kind. Apply the result and notify refinements below. Require digit-only
  uint32 number tokens throughout args before converting to native numbers.
- Otherwise select the catalog key under `$defs` in [service.schema.json](service.schema.json).
  Always select the named definition. The scope, grant, HTTP and trace records describe test context.
  Never derive admission from the payload. A manifest is a response body.
  Compatibility tags denote exact supported readers. Ignore unknown manifest
  members and validate all declared ones.
- [Shapes](vectors/shapes.json) declare acceptance by schema and sender.
  Keep number spellings when loading the negative cases.

## Replaying shared traces

Start each case independently with empty state and clocks at zero. Compare
each step's expect and every stated observation. Use the declared owner,
actor and message ID. Restart preserves durable state only.

- [Effects](vectors/effects.json) separate S send decisions from D receipt.
  A new send allocates the ID. Later sends with new false concern the same
  unresolved operation (prior responses lost). Readback signals S settlement.
  Call injects receipt independently, including malformed retry scenarios.
  Refusal injects a pre-reservation decision. Claim acquires the only
  dispatch right. Finish offers a handler result. Replays include saved data.
  `advance` adds ms to both clocks. Start with a newly provisioned empty
  ledger. Both `restart` and `loss` reset only D uptime. The latter injects
  loss at boot. Use `detect-loss` at current uptime. A `server-restart`
  resets only S time. Its `unknown` array lists IDs requiring readback.
  The reference model checkpoints all terminal ages together at each whole
  minute of boot uptime while they exist. At reboot credit only complete
  minutes of each record's age at the last checkpoint. The `saved_ms` field
  gives the last checkpoint time in this boot, initially zero. The `fill`
  step reserves 63 copies of its message, appending decimal 0 through 62
  to its ID. Count observes ledger occupancy
  with reclamation at the first eligible instant. Other implementations may
  retain longer if they reclaim eligible slots under pressure.
- [Jobs](vectors/jobs.json) distinguish receiver input (job, with ack indicating
  the required reply) from sender input (queue, with job_ack delivered back).
  Restart increments the socket from s1 to s2 and so on. Resend lists latest
  progress by direction. Progress on an ack step identifies the newly sent
  checkpoint. Higher revisions retire older reports in both directions on
  queue and on authorized receipt. Advance adds ms on the live socket while
  S waits for an ack. In `resolve`, `device_revision` is the revision read
  from `job.status`. Its absence means D does not know job j. When supplied,
  `device_content` gives D's stored assignment (state, progress and optional
  reason) for comparison with S's current assignment. Only a matching revision
  and content yield `acked`. Otherwise apply J2's revision rule.
- [Releases](vectors/release.json) start idle, running and selecting confirmed
  slot 0 containing ASCII old, with empty slot 1 and synthetic marker 1.
  Last starts at -1 (no concluded selection). Use ASCII image bytes. Local
  compatibility is t25s, dual, esp-app, rollback, app2, pack1 and store1.
  Compare running and selected slot indexes after each step. Preserve the
  marker and confirmed fallback. Expect names a phase, outcome a durable
  conclusion. Use `boot-candidate` or `boot-previous` to identify the app
  that started after selection. `mark-valid` pauses a successful local health
  check after the bootloader validity write and before outcome persistence.
  A reset before that write returns to the previous app. Timeout in
  pending-boot supplies no healthy local observation.
- [Notifications](vectors/notify.json) begin with an unfinished turn. A new
  sid means reconnect. Blocked suppresses D's send. Skip suppresses S's
  effect and spoken response. End records receipt of turn_end. Advance adds ms.

## HTTPS

[Routes](routes.json) list per-listener methods and paths, allowed principals,
request and response media types and caps, deadlines and success codes.
Substitute one opaque ID per placeholder. Sim uses isolated doubles. Demo
has only its challenge POST. Never follow redirects. Range is denied.
Restart partial downloads from byte zero within the R2 attempt budget.

For each [case](vectors/http.json), copy the named request, shallowly replace
fields with change and remove null fields. The base name grants no authority.
Use synthetic h1/d1 in the admitted mode, generation 1 and time 50 ms.
The `listener` field selects the handler. Use `origin_header` for the demo
Origin check. The `bindings` count gives the number of enabled device and
household matches, defaulting to one.
Stop at the first failure in this order.

1. Listener allowlist, path and method (404).
2. Query, Range or malformed headers (400).
3. Device credential (401), scope, grant or foreign demo Origin (403),
   device binding (409), quota (429), overload (503). Binding requires
   exactly one enabled device and household. The anonymous demo skips
   device credentials and binding.
4. Media type (415), declared length (413).
5. Atomically consume a capture grant before the first body byte.
6. Actual bytes or response_bytes over cap (413), timeout, body schema (400),
   revision conflict (409).

Use elapsed_ms from first request byte after TLS and stall_ms for the longest
gap without received bytes. Asset and artifact stall at 10 s. Artifact
failures spend one download attempt. Reject means local integrity or target
failure. Honor Retry-After on 429 and 503. Check caps throughout transfer.

Compare the first status with expect. Lost simulates a lost response. Client
is D's terminal result, with no second upload. Probe is an independent
server test at 51 ms using the clean vision base and the same grant state.
A 200 proves the first refusal left it usable. A 403 proves consumption.

## Version and extension rule

The service lock is SHA-256 over compact sorted ASCII JSON with keys
`service_revision`, `voice_digest` (PR-028 lock digest) and `files`. The latter
maps lifecycle.md and every JSON path here except lock.json to lowercase
SHA-256 of exact bytes. Paths are relative, with slash separators.

Feature owners add matching typed argument/result schemas and positive,
denial and restart cases in their own `contracts/tools/<feature>/` namespace
(or `contracts/release/` for SV-043). Reference this revision and digest,
retain these bounds and scope checks, and declare sender, response, byte cap
and deadline for additions. The common examples exercise envelopes only.
Reject unsupported methods until both consumers check the feature fixtures.
Changes to shared keys, limits, routes or semantics require shared-owner
review, a new revision, updated vectors and both endpoint pins.
