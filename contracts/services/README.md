# PR-016 · services-v1.0-rc3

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
  by kind. Additionally apply the result rule below for accepted job IDs.
- Otherwise select the catalog key under `$defs` in [service.schema.json](service.schema.json).
  Always select the named definition. The result definition is a refinement
  only. The scope, grant, HTTP and trace records describe test context.
  Never derive admission from the payload. A manifest is a response body.
  Compatibility tags denote exact supported readers. The example image is
  the three ASCII bytes abc. Check length and digest before activation.
- [Shapes](vectors/shapes.json) declare acceptance by schema and sender.
  [Effects](vectors/effects.json) and [jobs](vectors/jobs.json) start empty
  for each case. Use the declared owner and message ID. Each step has one
  expected outcome. Claim means acquire the exclusive dispatch right.
  Expire advances from receipt at 0 to the call deadline. Restart preserves
  durable state only. The status of a replay includes the original data.

## HTTPS

[Routes](routes.json) list method, exact path template, admitted profiles,
request media type and byte cap, deadline, success status to response type
and response cap. Substitute one opaque ID per placeholder. Use TLS and the
profile's own allowlisted origin only. Sim runs isolated doubles. Demo has
only its challenge POST. Never follow redirects. Range is denied for this
revision. Discard partial downloads and start from byte zero.

For each [case](vectors/http.json), copy the named request, shallowly replace
fields with change and remove null fields. The base name grants no authority.
Use synthetic h1/d1 in the admitted mode, generation 1 and time 50 ms.
A grant must match scope, generation, path ID and purpose and be unused
and unexpired. Consume a capture grant once upon admission. No secrets,
actual headers or payloads are required. Conditions inject admission,
capacity, job and integrity outcomes. Compare the numeric status or local
timeout/reject outcome. Reject means the recipient refuses inconsistent
bytes or target. A 413 case covers either declared cap before streaming.
Honor Retry-After on 429 and 503. Check the cap throughout transfer too.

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
