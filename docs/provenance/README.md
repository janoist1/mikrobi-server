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
- **Server use.** On 2026-12-22, `azure-speech-sdk`, `numpy-libgfortran` and
  `onnxruntime-eigen` were approved by the owner. Keep numpy's GPL and GCC
  runtime exception in `LICENSE.txt`. Keep onnxruntime's `ThirdPartyNotices.txt`
  and give recipients a pointer to the corresponding MPL-2.0 Eigen source.
  SV-047 must verify the exact source, including changes, before distribution.
  The [source portal](https://3rdpartysource.microsoft.com/) in the notices
  is a starting point for that check.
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
onnxruntime, opuslib-next and Debian libopus. The websockets and sherpa-onnx
holds remain. The Speech SDK has proprietary `terms`. Its record and wheel
approval use `LicenseRef-Microsoft-Speech-SDK-1.53.2`, which stands for LICENSE.md of
that wheel. The package gate accepts this reference for no other package and only
with the owner's `approved` record.
`notices/` keeps license texts that wheels omit, currently utf8_range inside
protobuf.

## Speech SDK 1.53.2

The ledger records wheel tags and SHA-256 digests. Both ARM64 archives
matched the supplied PyPI hashes. Linux x86-64 has a local digest only.
All unpacked files matched their archives. The three notice files are
byte-identical across wheels, under `.dist-info/licenses/licensefiles/speech/`
on Linux and directly under `.dist-info/` on macOS. All three declare
`azure-core>=1.33.0`. The `py3-none` tags are compatible with CPython 3.12
but each wheel contains platform-specific code.

**Installation.** Only the `speech` extra installs the SDK, for development and
tests. The image is built without extras. The SDK imports the credential and
exception types of azure-core (MIT). An override in `pyproject.toml` leaves out
requests, the HTTP client of azure-core that this use never calls, and with it
certifi (MPL-2.0), which has no owner approval. `tests/sv_012/test_sdk.py` imports the SDK and
builds a recognizer without either. A task that needs an azure-core client must
first get certifi approved.

**Scope.** LICENSE.md §1(a) expressly covers developing and testing applications
that integrate the Speech APIs. The owner also approved running our own
integrated server. The terms reserve other rights (§4) and give no separate
hosting grant. Confirm runtime rights with the applicable service terms
before live use. No standalone SDK offering, Embedded Speech (§3), live
or paid calls are approved here.

**Redistribution.** REDIST.txt lists `azure_cognitiveservices_speech-<VERSION>-*.whl`.
The table compares individual names in `azure/cognitiveservices/speech/`
against that file. Both Linux wheels have the same inventory.

| Platform | Listed by name | Absent by name |
|---|---|---|
| Linux | `libMicrosoft.CognitiveServices.Speech.core.so`, `libMicrosoft.CognitiveServices.Speech.extension.audio.sys.so`, `libMicrosoft.CognitiveServices.Speech.extension.codec.so`, `libMicrosoft.CognitiveServices.Speech.extension.kws.so`, `libMicrosoft.CognitiveServices.Speech.extension.kws.ort.so` | `libpal_azure_c_shared.so`, `libpal_azure_c_shared_openssl3.so` |
| macOS | `libMicrosoft.CognitiveServices.Speech.core.dylib` | `libMicrosoft.CognitiveServices.Speech.extension.kws.ort.dylib`, `libaudio_extension.a`, `libkws_factory.a` |

No image containing the SDK may be distributed until SV-047 checks the
installed files against the wheel listing and clears §§2 and 4 and third-party
duties. Distribution covers listed object code in an application that adds
substantial primary functionality. Distributors and external end users must
accept terms at least as protective of the code and Microsoft. We must defend
and indemnify Microsoft and hold it harmless for claims arising from application
use or distribution, including legal fees, except to the extent a claim rests
solely on unchanged distributable code. Preserve all notices. Avoid implied
Microsoft endorsement and source terms that force disclosure or modification
rights over Microsoft code.

**Data.** Under §5, using the SDK means consenting to its possible collection
and transmission of user and usage information to Microsoft for service
delivery and product improvement. Only some collection can be disabled.
Application data collection requires legal compliance and user notices.
ThirdPartyNotices.md lists `cpp_client_telemetry` and `opentelemetry-cpp`.
No Python telemetry opt-out was found in the three wheels. None ships
the separate telemetry extension named in REDIST.txt. Neither observation
establishes that telemetry is off. Leave the separate service logging option
`SpeechConfig.enable_audio_logging()` in `speech.py` unused.

**Updates.** Section 8 permits automatic checks, downloads and installation
without further notice, including system changes. Updates must come from
Microsoft or authorized sources. Actual update behavior was not tested.
