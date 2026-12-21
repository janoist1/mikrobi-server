# PR-028 · v1.0-rc3

Use the control schema root for either sender or select `#/$defs/D` (device)
or `#/$defs/S` (server). The direction comes from the transport. Objects are
open except for the closed telemetry maps and explicitly forbidden fields.
Only declared fields may be dispatched. Apply ENV-1 through ENV-4 on the
original UTF-8 bytes too. JSON Schema alone cannot count encoded bytes,
detect duplicate members, check integer spelling or enforce distinct job IDs.
PR-016 and feature owners supply service payload schemas.

A schema failure does not determine the wire error code. Apply the protocol
rules to the cause. An unsupported major, payload cap outside 512–1,275 or
missing mandatory capability requires `unsupported_profile`. Malformed control
fields generally require `invalid_control`. ENV-1 size failures use `too_large`.
Capability names and `emotion` use `[A-Za-z0-9_-]{1,64}`. Ignore unknown
well-formed offers. The `capabilities.tools` list contains distinct names.

Run `python -m tools.schema check` at the repository root. Inputs are the
frozen schema files and PR-005 manifest and fixtures. Success requires exact
manifest coverage, matching pins and one outcome per input. Every wire step
is shape checked in its own direction. State, order and negotiation denials
must have valid shapes. The checker counts those decisions separately and
leaves their execution to PR-005 and PR-017. Retired media bypasses payload
inspection per MED-2. Admission and transport events have no wire shape.

The lock digest is SHA-256 of compact, key-sorted ASCII JSON (no trailing
newline) with keys schema_revision, contract_revision, vector_revision,
vectors (verified manifest digest), binary.json and control.schema.json
(the latter two are lowercase SHA-256 hex of the exact file bytes).
A revision change requires coordinated review and new endpoint pins.
After rebasing onto approved PR-005 changes, regenerate the lock from the
repository root in one command, then run `python -m tools.schema check`.

```sh
.venv/bin/python -c '
import json
from pathlib import Path
from tools.schema.check import pin
root = Path("contracts")
manifest = json.loads((root / "v1/manifest.json").read_bytes())
(root / "schema/lock.json").write_text(json.dumps(pin(root, manifest), indent=2) + "\n")
'
```

For `python -m tools.schema bindings --lang cpp export.json` (or `python`),
export an object with exactly these members from the implementation.

- `lang` matches the command and `digest` is the lock digest.
- `binary` matches binary.json including ordered fields and both directions.
- `controls` maps each sender D and S to message names, each mapping to
  `required` and `optional` sorted arrays of declared member names including
  envelope fields. Forbidden members are excluded. Conditional requirements
  remain optional in the table. The digest pins field constraints.

Use `python -m tools.schema emit --lang cpp` or `--lang python` for constants
on stdout. Pin and compare these with independent implementations before PR-017.
