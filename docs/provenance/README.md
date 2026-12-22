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

- **Legacy fork code.** The owner approved ports of MIT-licensed fork code on
  2026-12-21, with the notice retained and each file reviewed first. Items with
  unclear rights stay on hold.
- **Dependencies.** Legacy pins, host metadata and coordinator-supplied PyPI
  metadata identify candidates.
  SV-004 and the consumer tasks need exact Linux ARM64 artifacts, bundled
  notices and applicable distribution terms before shipping them. SV-047
  checks the release manifest.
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

The package gate follows runtime requirements and activated extras in the
lock across platforms. Each direct runtime distribution needs a verified
`use` record at the locked version with matching canonical SPDX terms.
A transitive distribution can use the [wheel policy](../quality/dependencies.toml)
when its entire license expression is permissive and it has no ledger record.
An explicit hold blocks that fallback, so every record states its
`distribution`, or an empty value when it is not a Python wheel.

`policy` covers MIT, BSD-2-Clause, BSD-3-Clause, 0BSD, Apache-2.0, ISC,
Zlib, CC0-1.0 and PSF-2.0, including expressions made entirely of those
licenses. Use requires verified terms and retained notices. `approved`
records an owner decision and `pending-owner` records a decision still due.
`NOASSERTION` marks unresolved terms. SV-004 selected aiohttp, numpy,
onnxruntime, opuslib-next and Debian libopus. The Azure SDK, websockets and
sherpa-onnx remain held. `numpy-libgfortran` and `onnxruntime-eigen` record
bundled code whose terms `policy` does not cover. They hold distribution of
the image until the owner decides, while local and CI builds can use them.
`notices/` keeps license texts that wheels omit, currently utf8_range inside
protobuf.
