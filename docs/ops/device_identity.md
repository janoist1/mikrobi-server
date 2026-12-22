# Native device identity

SV-061 owns the offline transition for [v1.0](../PROTOCOL.md#transport-and-admission).
Only synthetic identities are used here. The owner controls provisioning and any live
[recovery window](../MIGRATION.md#slot-and-data-recovery).

## Legacy inventory

Schema review of the legacy discovery handler and authentication module found these roles.

| Input or record | Legacy use | Native treatment |
|---|---|---|
| Device and client identifiers | Required discovery inputs | Ignore for authentication and binding |
| Authentication switch and device exceptions | Control whether discovery issues a token | No exception path |
| Client, device, timestamp, signature and configured lifetime | Server verifies signature and age | Never accept, derive, translate or import |
| Original recovery material and discovery cache | Restore with the matched legacy pair | Leave under the original owner's control |

## Provision under one owner

1. Confirm the existing physical device and authorized household independently. Supply
   SV-005 household and device records from the owner inventory. Require one enabled device
   of the correct board per principal in an enabled household. Separate sim and robot listeners.
   Policy is fixed for the lifetime of a `NativeDirectory`. A changed binding blocks reopening.
2. Keep a dedicated, local, persistent directory outside the image and repository. Use a
   trusted path with trusted ancestors, owner-only access, mode 0700 and no inherited grants.
   Reserve the whole directory for `FileStore`. Never point it at legacy state. Use
   `MemoryStore` only for isolated tests. Give exactly one admission owner the store.
3. Inject a fresh high-entropy native credential per device out of band. Keep plaintext
   exclusively in the owner's provisioning channel and device store. Supply the server a
   `Credential` with its digest, increasing generation and UTC validity interval.
   The required `approves(device, credential)` callback must verify this exact issuance
   against the owner's independent native inventory. Never approve a rescue secret, demo
   grant or discovery value. The server cannot infer provenance from a digest alone.
4. Instantiate `NativeDirectory` with the owner clocks, store, records and approval callback.
   Use `create=True` exactly once for a verified virgin root. Default reopening requires
   existing state. Call `enroll` for the established principal and board. Never expose
   these owner operations or snapshot bytes through a route, diagnostic, backup export or CLI.

## Admission and lifecycle

- Serialize operations on the same owner. The API is synchronous. File-backed authentication
  can write on observed expiry. Run the entire file-backed owner away from the voice loop
  on a bounded serialized worker. Never concurrently mutate a live SV-005 directory.
- For voice, give the directory to SV-005 `AccessControl`. Only a successful authenticated
  replacement takes the old slot. Recheck `is_current` before effects. The session owner
  fences stale sockets, callbacks, resume records and grants under ADM-6.
- After exact [service routing and header validation](../../contracts/services/README.md#https),
  call `companion` on every operation using the listener board and request headers. Use
  only the returned scope for lookup. For existing grants pass their server-held `Companion`
  as `required` to match both scope (including epoch) and credential generation. Route,
  entitlement, purpose, quota and single-use grant consumption stay with the handler.
- Rotate with a fresh digest, higher generation and explicit overlap end. The previous
  interval ends at the earlier deadline. Validity includes the start and excludes the end.
  Expiry observed on authentication, enrollment or rotation is permanent across restart.
  Expiry alone leaves admitted voice sessions running. Revocation through a generation
  fences all sessions of that principal. Re-enroll with `rotate` above the saved floor.

## Interruption and undo

Revision 1 stores bindings, epochs, highest generations, active intervals and digests, and
all retired digests together. It contains no bearer values, quota usage or recovery material.
The 4 MiB limit fails closed without pruning history. A checksum detects corruption.
Filesystem ownership protects against substitution. A stale snapshot cannot overwrite a
newer one through the adapter. Never restore an older file over revocations.

The writer syncs a private 0600 stage, replaces the committed file in place and syncs
the directory. A leftover stage has no authority. After any storage failure stop admission,
fence outstanding work and re-establish exclusive ownership. With a trusted clock, reopen
the committed snapshot and reconcile uncertain expiry or revocation before readmission.
If state is missing, corrupt or unverifiable, stay fenced. Never initialize over a loss.
For an abandoned candidate revoke its grants and credentials, preserve the retirement
history and leave the original pair available for owner-controlled recovery.
