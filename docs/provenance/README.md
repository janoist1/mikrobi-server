# Server reuse and dependency provenance

[The ledger](server.toml) records the W0 decisions for the legacy server at
`fork/ai-robot` `d1aba69b` and the separate demo at `feat/web-demo` `8340af0f`.
Each record identifies the candidate, its evidence, the consumer tasks and the
conditions for use. Paths prefixed with `server/xiaozhi-esp32-server/` are in
the read-only legacy workspace. Use the record's revision for those paths.

## Code and tests eligible for MIT ports

The `port` entries cover selected Hungarian endpoint, phrase, segmentation
and dialogue rules, robot audio effects, story policy, home and transit
formatting, speaker decisions and regression assertions. Review the selected
lines when porting and supply fresh synthetic test inputs. The root MIT notice
identifies **Copyright (c) 2025 xinnan-tech**. Include that copyright and the
complete MIT permission and warranty text from the pinned root `LICENSE` in
all copies or substantial portions, including release packages containing
the ports. Preserve any additional notices that apply to the selected files.
The `rewrite` entries provide behavioral references for scoped v1 components.

## Holds and owner decisions

- **Dependencies.** Legacy pins and host package metadata identify candidates.
  SV-004 and the consumer tasks need exact Linux ARM64 artifacts, bundled
  notices and applicable distribution terms before shipping them. SV-047
  checks the release manifest. Native libopus has a locally verified
  BSD-3-Clause notice and its release artifact still needs selection.
- **Models.** Require the Silero weight release and license, and the speaker
  weight digest, model card and training-data terms. A filename referencing
  VoxCeleb identifies a lead for confirmation. Use deterministic doubles and
  retain neutral unknown-speaker behavior while the holds are open.
- **Demo and providers.** Both pinned revisions carry the same root MIT text.
  Confirm rights for demo-specific contributions, deployment identity with
  SV-002, and the owner account's Azure Speech and gateway/upstream terms.
  The owner must resolve public demo use, retention, output rights and spend.
- **Peripheral services.** Hold HomeStop and upstream feed use, photo vision,
  bag catalog and storage, and paid generation pending owner review. Use
  fabricated schedules, synthetic images and local service doubles.
- **Content and admin.** Author original prompts and private ingress UI,
  generate synthetic sounds and use a system font stack. Clear any proposed
  third-party prompt text, media, fonts or UI assets individually.

For Python distributions, `distribution` identifies the package by its
normalized name. The package gate requires a verified, approved `use`
record for each wheel reachable in the lock from runtime requirements and
activated extras across platforms. Each record must match the locked version
and canonical SPDX expression in the [wheel policy](../quality/dependencies.toml).
`verified` applies to the evidence named in the record. `NOASSERTION`
marks unresolved terms, and `pending-owner` marks an open owner decision.
Code-only `port` decisions carry the notice and scope conditions above.
