# Mikrobi server

The household's own voice server. Phase 1 ends after the current T25S runs [Mikrobi firmware](../mikrobi-firmware/README.md) against this service in daily use, passes the [parity checks](docs/MIGRATION.md#parity-checklist) and every [server/end-to-end](docs/SCORECARD.md) and [firmware](../mikrobi-firmware/docs/SCORECARD.md) 10/10 gate.

## What works today

It is an alpha for one household. Each task states in its [evidence](docs/evidence) what was tested.

- **Tested with doubles and the C++ sim robot over loopback TLS**: sessions, turns, cancellation and resume, streamed replies, tales, riddles and quizzes, volume and repeat orders, history, facts and daily notes, lamp and heating with a confirmation, weather, the add-on with its day limit and the owner's page.
- **On a robot**: one first trial with firmware `1.0.0-alpha.1`, which answered two of four questions ([FW-067](../mikrobi-firmware/docs/evidence/FW-067.md)). Everything that the server got after it has not been tried with a robot.
- **Never run live**: the add-on under a real Supervisor or on the Pi, a real Home Assistant, a tunnel, more than one real robot. No latency on the Pi is measured.
- **Not built**: voice profiles, photos and bag pictures, timetables, release service, web demo, remote tuning.

## Technology

Use Python with one asyncio session owner per socket, bounded shared workers for native or blocking work, and a separate admission path for the public demo. Keep Hungarian streaming recognition and synthesis on Azure and evaluate model choices on the existing gateway against the Sonnet reference. Retain local voice identification and Home Assistant (HA) integration. Package for the Pi 5 HA add-on environment behind Cloudflare Tunnel. Use Mikrobi v1 from the first session. The T25S, host-native sim robot and isolated web demo share one voice protocol. Each has a separate admission policy.

## First milestone

Run the Python service against the [macOS/Linux sim robot](../mikrobi-firmware/docs/ARCHITECTURE.md#sim-robot) before building the ESP-IDF target. Exercise synthetic audio, cross-language conformance, cancellation and N-client isolation offline. The first end-to-end exit requires an approved live Hungarian conversation and follow-up on the host. Continue on the Mac through household and peripheral parity. The [flash gate](docs/MIGRATION.md#flash-gate) permits one early architecture probe. Device qualification follows the complete sim build.

## Start here

1. [Quality](docs/QUALITY.md) defines contract, CI, review and release regression gates.
2. [Architecture](docs/ARCHITECTURE.md) defines process boundaries, stores, budgets and source rights.
3. [Protocol](docs/PROTOCOL.md) defines v1 admission, client profiles, media, control and conformance for both repositories.
4. [Work breakdown](docs/TASKS.md) owns server tasks and all shared PR tasks. The [joint schedule](docs/SCHEDULE.md) books 158 tasks across four parallel AI sessions and one robot. Start with the [four path reservations](docs/SCHEDULE.md#start-together).
5. [Migration](docs/MIGRATION.md) is the runbook for baseline, reversible trials, cutover and acceptance. Read [agent rules](AGENTS.md) before implementation.

## Run the quality gates

Use CPython 3.12.12 and uv 0.9.13 on `PATH`. CI installs uv from the hash-pinned requirements in `docs/quality/uv-bootstrap.txt`.

```sh
tools/ci.sh
```

The script syncs locked wheels into `.venv/`, builds the editable package locally, and runs Ruff, strict mypy, compileall and pytest with independent coverage checks. It validates coverage in a fresh run directory and writes numeric evidence to `build/gate-evidence/`. Run `tools/ci.sh --fast` for pre-commit checks. The last stage runs the C++ sim robot and needs a checkout of `mikrobi-firmware`, see [interoperability](docs/QUALITY.md#interoperability-stage). `tools/ci.sh --server` leaves it out. [Gate design and proof](docs/quality/GATE_PROOF.md)

## Language

The robot speaks the language that `MIKROBI_LANGUAGE` names in the environment of the server process. The default and only one so far is `hu`. The server does not start with any other value. See [the language pack](docs/ARCHITECTURE.md#language-pack).

## Layout

| Path | Responsibility |
|---|---|
| `src/mikrobi/` | Runtime, v1, sessions, media, providers, dialogue, memory and tools |
| `tests/` | Unit, replay, integration, recovery and load tests |
| `contracts/` | Shared synthetic vectors and wire schemas |
| `tools/` | Gates, benches, comparison, and `talk/` for a trial from the Mac |
| `addon/` | The running server (`v1/`), its provider sets (`speech/`), the HA add-on with the owner's page (`supervisor/`) and the ARM64 image (`build/`) |
| `docs/` | Decisions, work orders and shared contracts |

Keep the legacy production pair intact while testing isolated candidates. After all pre-cutover gates pass, install both Mikrobi firmware slots and switch the add-on, route and single writer. A full rollback re-flashes the archived legacy binary and restarts the matching legacy add-on with reconciled state. Keep both new repositories as siblings for relative links.
