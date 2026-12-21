# Legacy reference and household acceptance

W0 offline inventory for SV-002. Version references and behavior categories only. Every trial below is open. The [migration checklist](../MIGRATION.md#parity-checklist) defines required behavior. Source availability alone cannot establish deployment or daily use.

## Four evidence sources

| Source | Version evidence | What it establishes |
|---|---|---|
| Pinned comparison snapshot | `fork/ai-robot` at `d1aba69b`, upstream base documented as `v0.9.9` / `90242ce4` | Server behavior inspected below. The assessed client source was `009edb58` plus local changes. FW-001 must identify the installed client. |
| Running service | Pi 5 HA add-on and gateway expected. Running image, fork, overrides, gateway and model revisions unknown. The inspected add-on `FORK_REF` reads `b85b076f`, a descendant of `d1aba69b` with additional demo, scope and OTA handlers. | The file pins a build input. Under PR-003 the operator must compare approved version metadata with the archive, record any runtime divergence and confirm an ordinary turn before freezing M0. No live inspection here. |
| Optional demo | `feat/web-demo` at `8340af0f` | Separate admission, budget, speech and privacy code. Check deployment and public-use rights with the owner and SV-003/SV-041. Neither branch presence nor the newer build pin proves enablement. |
| Historical Pi notes | `SERVER_FORK.md` records earlier pins including `a29dc8b0`. `ADMIN_PANEL.md` mentions add-on versions `0.1.2`, `0.1.3`, device `2.6.0` and revisions through `d1aba69b`. | Historical ingress, feature and update evidence only. Keep earlier Pi 4 measurements separate from Pi 5. No current compatibility or resource limit follows from these notes. |

## Build, speech and routes

`SERVER_FORK.md` describes packaging a Git archive at the add-on pin, with a separate development override and persistent data. `ADMIN_PANEL.md` describes private HA ingress and staged admin features. SV-051 and the operator must reconcile image, runtime source and data versions for rescue. Preserve one matched legacy pair under [the recovery procedure](../MIGRATION.md#full-legacy-rollback).

The [architecture](../ARCHITECTURE.md#one-hungarian-turn) identifies Azure Hungarian speech and the Sonnet gateway. The pinned OpenAI-compatible adapter streams chat completions and function calls. Compare stable persona and scoped context, tool dispatch, direct answers and failure handling. Check `test_llm_guard`, `test_prompt_cache_split`, `test_azure_stream_turns`, `test_tts_azure_segments` and `test_tts_azure_abort`. The gateway operator and SV-014 must confirm actual adapter, upstream model revision, routing and limits before PR-003. SV-003 owns terms and retention clearance.

| Legacy surface | Comparison snapshot `d1aba69b` unless noted |
|---|---|
| Robot WSS `/xiaozhi/v1/` | Advertised voice path. `websocket_server` and hello, listen, abort, ping, IoT and MCP message handlers cover control and binary speech. Device tools depend on advertised capabilities. |
| Standalone HTTP discovery and update | `http_server` registers `OTAHandler` for GET/POST/OPTIONS `/xiaozhi/ota/` and GET/OPTIONS `/xiaozhi/ota/download/{filename}`. |
| Companion HTTP | `VisionHandler` serves GET/POST/OPTIONS `/mcp/vision/explain`. `DeparturesLineHandler` serves GET `/xiaozhi/departures/line`. |
| Internal services | The alternate management mode registers GET `/internal/shared-mcp/catalog`. Private admin UI and `/api/` operations run on a separate listener. Check `test_admin_api` and `test_admin_audio`. Keep both surfaces private. |
| Optional demo at `8340af0f`, merged at `b85b076f` | Conditional registration at the add-on pin. Check `test_demo_admission`, `test_demo_budget`, `test_demo_protocol` and `test_demo_privacy`. |

SV-050 and the operator own verification of routed methods, origin restrictions, path precedence, unrelated clients and the complete rescue bundle. The table describes registrations. It grants no exposure and adds no legacy route to Mikrobi v1.

## Add-on pin delta from `d1aba69b` to `b85b076f`

These are source registrations and state categories. SV-050 must verify board, demo and OTA precedence and exclusions for rescue. Keep every `/api/` operation below on private ingress.

| Area | Added behavior, routes and state | Enabled and confirmation owner |
|---|---|---|
| Board | `board/routes.py` registers GET `/board/{token}`, `/board/{token}/live` and `/board/static/{name}`. Private GET `/api/boards` and POST `/api/boards/rotate` manage scoped links. `board/links.py` persists bindings and generations. | Unknown · PR-003 operator and SV-050 |
| Device proof | `device_auth.py` adds mode-dependent device checks, replay protection and limits for robot admission and HTTP operations. Check OTA challenge, WSS, departures, vision scope, device enrollment and household bindings. | Unknown · PR-003 operator and SV-005 |
| Demo | `http_server.py` registers POST `/xiaozhi/demo/session` when configured. `websocket_server.py` selects WSS `/xiaozhi/v1/?demo=1`. Verify admission, usage budgets and isolation. | Unknown · PR-003 operator and SV-041 |
| Speech | `providers/tts/multi.py` and `engines.py` add selectable engines and fallback chains including Azure, Google and Piper. Private GET/PUT/DELETE `/api/tts` and POST `/api/tts/preview` control selection and preview. `tts_select.py` persists per-device choices and metrics. Pin the effective engine and voice revision for M0. | Unknown · PR-003 operator and SV-015 |
| OTA device | Conditional GET `/xiaozhi/ota/v1/check`, `/xiaozhi/ota/v1/images/{sha}.bin`, `/xiaozhi/ota/v1/bootstrap/{token}.bin` and POST `/xiaozhi/ota/v1/report` in `ota/http.py`. `otaMessageHandler.py` and `ota/consent.py` handle device messages and spoken consent state. | Unknown · PR-003 operator and SV-043 |
| OTA administration | Private GET `/api/ota`, POST `/api/ota/releases`, POST/PUT `/api/ota/channel` and PUT `/api/ota/releases/{sha}/reverify`, `/api/ota/releases/{sha}/revoke`, `/api/ota/keys/{key_id}/reenable`, `/api/ota/devices/{device_id}/{action}`. Reconcile release images, trust status, channels, device assignments, bootstrap, events and previous state in `ota/store.py`. | Unknown · PR-003 operator and SV-043 |
| Jokes and riddles | `plugins_func/functions/humor.py` adds the `tell_joke` and `get_riddle` model tools. | Unknown · PR-003 operator and household owner |

**Open parity decisions for the household owner before PR-003.** Decide whether the joke and riddle tools carry forward. Decide whether board access must carry forward, including live updates, link rotation and denial of retired links. Separately decide which devices require proof and which admission and recovery journeys must pass, including missing or replayed proof. Record both decisions before freezing M0. Neither is an existing checklist pass.

## State and actual use

- History includes daily turns, compressed archives, spoken progress, tool outcomes and deletion. Family facts, dated digests, learned phrases, roles and story settings have separate lifetimes. See `test_history_store`, `test_spoken_history`, `test_family_memory`, `test_memory_digest`, `test_phrase_learning` and `test_story_mode`.
- Separate recognition profiles, enrollment, review decisions and authorized voice archives from text. Check `test_voiceid_review` and `test_voiceid_integration`. The owner and SV-028–SV-030 must confirm consent, retention, low-space and deletion policy.
- Inventory device state, tuning, usage limits, scheduled notices, diagnostics and release assets separately. Reconcile external HA effects, bag claims, catalog, leases, jobs and desired versus actual playlists with their respective authorities. Distinguish temporary camera input from durable assets. SV-025, SV-037–SV-040 and the operator must identify actual stores, writers, backup coverage and recovery boundaries.
- The [daily rule](../MIGRATION.md#daily-use-rule) calls for both wake phrases, follow-up, story, a reversible home interaction, interruptions and overnight idle/reconnect. The household owner must confirm priorities, enabled devices and optional journeys before M0 under PR-003. Actual frequency and settings are unknown. PR-026 counts real use and PR-014 records the owner's final decision.

## Parity trials and decision authority

Use synthetic cases first. Physical checks and reversible actions require separate owner approval and restoration. Record build pair, counts, failures and undo for each row. PR-027 repeats the matrix on the exact release pair.

| Check | Trial and expected outcome | Deciding authority |
|---|---|---|
| Voice and conversation | Try Hungarian wake with and without greeting, button, follow-up, silence, retry, sleep and exit. Interrupt filler and answer. Hear complete words, no echo reply or stale next turn. | Household listener and PR-009 operator, with acoustic traces |
| Wake words | Exercise both approved phrases offline and online in quiet, near misses and robot playback. Count misses and false wakes and check the first ordinary upload. | FW-013/FW-021 bench operator and PR-027 reviewer |
| Eyes | Compare expression and QR reference states while speaking. Check attention, thinking, buffering, timed emotion, sleep, errors, task badge and information line under load. | Household viewer and FW-025 operator under PR-009 |
| Earcons | Identify explicit start, falling end, completion and offline cues. Check clean first syllable and no cue during reply. Request explicit acceptance of visual-only automatic resume. | Household owner with PR-008 acoustic evidence |
| Controls and battery | Reconnect, change volume, abort, dim and wake again. Check charging and low battery warnings and update refusal under low power. | FW-024/FW-042 bench operator and PR-009 owner |
| Admin | Exercise status, history and deletion, family, digests, tool outcomes, bag jobs, diagnostics, masked settings, story, voices and tuning. Deny direct and unauthorized requests. | HA administrator under PR-009 and PR-010 |
| Households and memory | Overlap two scopes with different facts, dated memories, histories, corrections, limits, roles, tools and jobs. Delete and restart. Check isolation again. | SV-034 isolation reviewer and PR-009 operator |
| Voiceprint | Try explicit and introduction enrollment, unknown and ambiguous matches, correction, review, clustering, archive limits, low-space stop and forget. Disable and verify neutral identity. | Household privacy owner and SV-030 reviewer under PR-009 |
| Story | Run two stories, slow and pause one, change tempo by speech and admin at the next sentence. Cancel and continue only from heard content. | Household listener and PR-009 operator |
| Home Assistant | Ask status, resolve ambiguous on/off, confirm one reversible change and read back. Check brightness, thermostat bounds and timeout without duplicate execution. | HA owner using state readback under PR-009 |
| Bag BLE | Scan, choose between two named bags, rename, inspect, change brightness, play, animate, edit playlist and remove. Lose an acknowledgement and verify resource contents and radio release. | Bag owner and FW-035 operator under PR-010 |
| Bag cloud | Claim, list, lease, request text and photo generation, test busy, cancel, progress and delayed upload. Interrupt and restart. Reconcile playlists and verify one completion, charge and write per successful job. | SV-040 job reviewer and bag owner under PR-010 |
| Camera and vision | Request description and photo generation separately. Deny concurrent, expired, wrong-purpose and oversized input. Verify camera and temporary storage release. | Household privacy owner and FW-032/SV-036 operator under PR-010 |
| Wi-Fi QR | Exercise offline setup, outage and user-requested setup. Verify valid join, rejection, timeout, cancel and return to the saved network without private diagnostics. | Device owner and FW-031 operator under PR-010 |
| Transit departures | Ask for the next departure and check active line, stale and empty results. Cross four windows, Budapest DST and quiet hours. Hear one eligible notice then idle with clean dialogue history. | Household owner and SV-035/SV-039 schedule reviewer under PR-010 |
| Remote audio tuning | Discover supported controls, change and read effective and pending state. Reject invalid and stale writes, reboot, verify persistence and restore safe values. | Device owner and SV-033/FW-028 operator under PR-009 |
| Web demo | Use headless entry, challenge and anonymous speech alongside robot traffic. Check packet duration and deny replay, excess use, household tools and storage. | SV-056 and PR-011 isolation reviewers under PR-010. Public enablement belongs to the owner. |
| OTA and recovery | Rehearse two builds, offline validation, interrupted transfer, failed pending boot, partial pack, prior schema and service reversal. Check a single writer and a known-good turn on both returns. | Exclusive recovery operator and release owner under PR-012 |
