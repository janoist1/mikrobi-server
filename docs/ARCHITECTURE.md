# Server architecture

The new service owns sessions, speech, household behavior and deployment. Use the existing Pi 5 HA add-on environment and Cloudflare Tunnel. Keep Azure Hungarian speech, the Sonnet gateway and existing bag and transit providers behind small adapters. Preserve feature behavior without inheriting the fork's connection object, runtime or deployment tree. [Protocol](PROTOCOL.md) defines the single Mikrobi v1 contract. [Migration](MIGRATION.md) owns operating gates.

## Simulator first

Build the Python service and the [host-native C++ sim robot](../../mikrobi-firmware/docs/ARCHITECTURE.md#sim-robot) together. W0 pins synthetic metrics, the portable HAL and v1 fixtures. W1 first runs a deterministic two-turn Hungarian dialogue with local doubles over real loopback WSS. PR-017 decodes the wire independently in both directions. PR-023 then requires an approved live host exchange through Hungarian ASR, the gateway and TTS, including playback and automatic resume. Keep a speaker test separate from the independent acoustic measurements on the T25S.

After PR-023 cross-build on the Mac and stage the isolated Pi service with the sim robot. Freeze admissible A evidence and gaps. Apply the [flash gate](MIGRATION.md#flash-gate) for one early load probe. Finish household and peripheral journeys with HAL doubles, synthetic fixtures and approved numeric replay. Complete M0 on unchanged A before comparing feature-complete C in W5. Real wake, resume, boot, memory, CPU and acoustics remain device gates. Keep production on the original pair through W6. Switch the service with compatible firmware under the [runbook](MIGRATION.md#runbook).

### Sim and load tests

- SV-058 provides fake clocks, deterministic providers, HA and storage doubles. SV-063 composes the actual server path with a fresh test root. Run scripted WAV and headless fault scenarios on every relevant change. Refuse external network, paid calls and household effects in CI. FW-063 compares the shared media timeline with approved numeric golden results.
- FW-064 launches N real client instances from the same portable core. Assign separate synthetic credentials, roots, quotas and local clocks. Use fixed seeds for correctness and real pacing for load. Compare N=1 and N=4, with two simultaneous turns across two households, overlapping IDs, backpressure, reconnect, revocation and cancellation. Measure harness saturation separately.
- SV-064 catches early scope failures. SV-034 adds 100 interleaved household turns. SV-046 adds a web demo client outside N, overload and 100 churn cycles. PR-011 substitutes one T25S for one of the four simulated peers on the Pi, preserving the workload and measuring HA impact.
- The web demo is another [v1 voice client](PROTOCOL.md#client-profiles). Share media and turn code, keep anonymous state, challenge admission, spending limits and process isolation separate. Exercise the web controls with synthetic DOM and audio events plus HTTP/WSS clients. No browser launch or public exposure is needed.

## Process boundaries

Use the fresh ARM64 image from `addon/build/`: CPython 3.12.12, the same interpreter as the gates, on Debian 13, pinned by digest, with only locked runtime packages. Every selected wheel has a CPython 3.12 Linux aarch64 build. aiohttp serves both HTTP and WebSocket, so there is no separate WebSocket package. opuslib-next binds Debian's libopus, and onnxruntime runs with its telemetry disabled (`ORT_DISABLE_TELEMETRY=1`). The owner has approved the terms of the Azure SDK, but the image stays without it until SV-047 clears distribution. Confirm the interpreter, native wheels, Azure SDK, memory and gateway on the actual Pi before freezing the runtime.

The process moves from starting to ready, draining and stopped. The first SIGTERM or SIGINT closes admission and starts the drain deadline (5 s by default), which counts from the receipt of the signal. The readiness check is the ordering point: a signal received before it refuses readiness or admission, and one received after it counts as after the commit, so that work is drained. The deadline, a second signal or cancellation of the service cancels leftover work once, and the work can then finish its cleanup.

A native timer ends the process two seconds after the deadline, also when work ignores cancellation, blocks the event loop or fills the log pipe. Python starts that timer when it dispatches the signal, which happens only between bytecodes. A native call that never returns is therefore not covered. The container stop timeout bounds it with SIGKILL, and SV-051 must set that timeout above the drain deadline plus two seconds.

Exit status is 0 after a clean drain, 1 when the service itself fails or the native timer ends it, 2 for a rejected config and 3 when the drain cancelled work. A failed unit of work is contained: it is reported and changes neither its siblings nor the exit status. Work must not raise `SystemExit` or `KeyboardInterrupt` in a task that it creates, because asyncio raises both out of the event loop. That ends the process with status 1. 

At startup the process keeps its stdout for its own redacted records and points descriptors 1 and 2 at `/dev/null`. Text that Python, a library or a native library prints therefore cannot reach the logs, also during interpreter shutdown. The cost is that native abort messages are lost, so a native crash shows only as the exit status or signal. Uncaught errors, and log records that reach the root logger, still leave a record with the logger, level and exception. A logger that does not propagate loses its records. An exception is named only when its class is on a fixed list, and otherwise as `other`. By default no socket listens. The optional health listener binds only to 127.0.0.1.

Never layer over the historical server image. Use a distinct add-on identity, ports, release ID and data root during trials.

| Module | Responsibility |
|---|---|
| `runtime/`, `runtime_workers/` | Startup, readiness, graceful drain and redacted records, worker processes |
| `identity/`, `identity_migration/` | Admission, scoped principals, quotas and revocation, and their stored state |
| `adapters/v1/` | Hello, decoder validation, event translation, control order and writer fencing |
| `sessions/` | One session owner, turn tasks, local clocks, cancellation and resume |
| `media/`, `providers/` | Opus, voice activity, endpoint, output pacing, streaming recognition, gateway and synthesis |
| `dialogue/` | Prompt, turn and intent, tales, quizzes and riddles |
| `language/` | The language of the robot: its pack, and helpers for words that know no language |
| `tools/` | Tool registry, home control and weather, volume and state of the robot |
| `storage/`, `memory/` | One SQLite writer, history, facts, notes of a day, asked solutions |
| `metrics/` | Monotonic marks of a turn |
| `addon/v1/`, `addon/speech/` | The server that joins all of this for the robots of a household, and its provider sets |
| `addon/supervisor/`, `addon/build/` | HA add-on, day limit, owner's page behind the ingress, and the image |

The first ten rows are under `src/mikrobi/`. Not built: voice profiles, deferred jobs, vision, transit, releases and the public demo. What this document says about them is a plan.

The robot process owns its event loop, HTTP and WSS listeners, private ingress site and storage writer. The demo has its own process, limits, provider budget and ephemeral state, with no household storage or tool access. Match its isolated origin and exact path before the robot handler. Use existing tunnel infrastructure. Route only allowlisted public WSS and HTTPS endpoints, never metrics, debug, admin or internal readiness. Keep the candidate private until owner-controlled tests. A supervisor must isolate demo failures and stop admission before draining on shutdown.

## Language pack

The code is English. What the robot says, the words it listens for and the grammar behind them are in `src/mikrobi/language/hu/`. `MIKROBI_LANGUAGE` picks the pack once per process, `hu` by default, and any other value stops the start with an error. The launchers in `tools/talk/` and the add-on do not pass it yet, so they start with the default.

- Use `from mikrobi.language import pack`, then `pack.<subject>.<NAME>`, for example `pack.replies.CALLED`. Read it where it is used, without a copy under another name.
- One module per subject of the pack, imported in `hu/__init__.py`. Names are English and say the meaning. A sentence with a value in it, or a rule that only Hungarian has, is a function of the pack with plain arguments.
- Whatever decides, counts or keeps state stays in its own package and asks the pack. The pack imports only `language/text.py`: folding of accents, clauses, runs of words. `language/request.py` needs words of the pack, so the pack cannot use it.
- The names of the voices are configuration and stay outside. The process of the recognizer has an empty environment, so it always takes the locale of the default language. A second pack has to send it there.
- The notices of all ported words are in `language/__init__.py`.
- `tests/sv_079/` refuses an accented letter in `src/` and `addon/v1/` outside the pack. Its list of files that still have some can only shrink. Hungarian without accents is for the reader to find.
- Until the last file has moved, `dialogue/phrases.py` and `media/endpoint/hungarian.py` pass the old names on.

## Concurrency and pressure

1. Authenticate and resolve a scoped principal before opening providers. Freeze an immutable per-session view of household policy and device capabilities. Share read-only configuration, immutable model weights and connection pools. Keep decoder, VAD recurrent state, recognizer, prompt, story tempo and dialogue per session or turn.
2. Run one bounded reader, session mailbox and ordered writer per connection. A structured task group owns the active turn and its provider requests. One turn at a time. Tag every callback with socket epoch, turn and stream. Only the session owner mutates transitions. On abort, invalidate first, purge media, acknowledge independently of slow joins, cancel remote requests and stop all locally owned turn work within 100 ms. Terminate non-cooperative local workers inside that deadline. Hold admission until the worker exits. Fence callbacks and preserve effect reconciliation state.
3. Put blocking calls and CPU-heavy decode, VAD, voice embedding and file work behind separate bounded executors. Trial two ordered media workers, two blocking SDK/I/O slots, one voice worker with capped ONNX threads and one disk writer shared across robots. Reserve capacity before submitting. Account for native SDK threads separately. SDK callbacks use a bounded thread-safe bridge and event-loop wakeup. A timeout does not free a slot until the worker finishes or its isolated process exits. Apply total deadlines and open a degraded path on repeated timeouts.
4. Start with two active robot turns across distinct devices, four connected robots, one demo and one concurrent optional inference job. Reserve robot capacity before demo or batch admission. Qualify N=4 connected devices, two active turns across at least two households and one active demo in the mixed-load trial. Owner changes to N require corresponding load evidence. Bound process and per-household rates, active ASR/TTS slots, gateway concurrency and rolling usage. Refuse surplus before issuing paid work.

| Queue | Starting limit | Full or stale action |
|---|---|---|
| Control | 32 small events per socket, four reserved for close, health and cancel | Coalesce progress, then cancel/close a wedged peer |
| Inbound | 500 ms startup history plus 200 ms live, bounded also by selected packet size and count | Drain history in timestamp order. Cancel a missing prefix or overflow with an explicit retry. |
| ASR bridge | 800 ms mono PCM, 25.6 kB, oldest age alarm at 500 ms | End turn visibly on loss. Never infer silence from delay. |
| Text and TTS | Four segments, 2,048 UTF-8 bytes each, plus ≤1 s synthesized PCM. A thinking filler is held whole instead, ≤4 s (192 kB), so that a ready answer can replace it before it sounds | Pause pulling upstream or cancel. Bound overall reply length and provider time. |
| Encoded output | ≤400 ms, ≤20 packets and selected byte cap per packet | Pace from actual device depth, cut stale epoch, enforce 250 ms normal write deadline and 100 ms local abort |
| Persistence | 128 bounded event descriptors and independent capped archive spool | Reserve before durable effects, backpressure jobs, shed optional archive with visible alarm |

Set a provisional Pi event-loop p95 lag budget of 20 ms during mixed load. Track writer waits, queue ages, CPU, RSS, workers, native threads and discarded callbacks. After 100 churn cycles target ≤10% RSS growth from warmed steady state and return to baseline outstanding tasks. Record system memory pressure, throttling and impact on HA while both add-ons run. Reduce candidate concurrency or isolate a compute-heavy provider on evidence. Reject demo requests before degrading a household turn.

## One Hungarian turn

- Inspect packets, decode and reconstruct the 16 kHz timeline. Reblock 320/640/960-sample input for **512-sample Silero** windows. Keep VAD gain separate from ASR input. Start streaming Azure recognition with clean pre-roll and per-household phrase hints. Preserve partial freshness and learned corrections.
- Use media time plus recognition progress for endpointing. Keep explicit manual stop, quick commands around 450 ms, adaptive complete clauses near 800 ms and longer incomplete holds near 1.8 s as initial references. Sweep 350–750 ms only on eligible complete requests. Test 400–900 ms Hungarian hesitations and named entities. A network gap never proves silence. Allow at most one bounded empty-stream retry on eligible substantial speech.
- Start speculative local speaker identification during the utterance. Limit waiting after endpoint to 150 ms. Unknown or ambiguous speakers get neutral behavior. Ask only if identity matters. A voice match cannot grant access. Keep identification, supervised enrollment, adaptation, archive and deletion distinct.
- Handle short wake replies, sleep/exit fallback, clarification and tool results directly where appropriate. Preserve the child-friendly Hungarian persona, stable prompt prefix and scoped dynamic context. Stream model text and validated tool requests. Compare the Sonnet baseline and owner-approved low-latency model choices against the shared acoustic and Hungarian quality gates. Enforce time, cost and recursion limits. Confirm ambiguous home actions. Use direct Hungarian results for deterministic tools.
- Segment for Hungarian punctuation, numbers and abbreviations. Preserve robot timbre, story SSML, sentence pauses, per-session tempo changes and sentence emotions. Trigger optional thinking filler at 2.5 s only if still waiting. Fence filler and actual reply separately. Maintain a persistent synthesis HTTP pool, reblock provider PCM at 24 kHz to the negotiated Opus size and pace. All v1 clients get distinct thinking, media and drain events. Only committed speech belongs in spoken history.

## Data, effects and administration

- Use local SQLite with one serialized writer for scoped records, idempotency, job leases, quotas and schema versions. Keep large audio and model files in a private persistent volume outside the image. Enforce household partitioning on every lookup, with device, speaker, session and operation subscopes as appropriate. Deny missing scope. Avoid mutable global roles, prompt caches or provider instances. Production imports run locally under the owner's control. No household values or media in source, traces or fixtures.
- Preserve full text history with a compressed daily archive after three days, deletion controls, editable family facts, up to eight dated digest notes per finished day and a regenerate-today action. Keep voice recordings in the separately authorized archive, including its distinct review, retention and low-disk policies. Preserve the documented 5 GB free-space stop. No silent purge or new cloud archive. Test deletion across indexes, archived objects, derived data and rollback journals. Carry forward owner policy only after verification.
- Expose an admins-only HA ingress site on a separate internal listener. Validate proxy source and ingress authorization, require mutation protections, scope reads and writes, mask settings and redact diagnostics. Cover online status, task history, voice review, story, family, tuning, tool outcomes and device health. Keep it outside public routes.
- Device effects use typed, authorized methods. A transactional operation record precedes dispatch. Reconcile ambiguous outcomes by reading state. Never automatically repeat a home action, cloud generation or BLE upload. Preserve bag claims, names, leases, desired/actual playlists, cloud status and checkpointed delivery. The robot performs BLE. Gate photo and vision uploads by a single-use purpose grant. Separate scheduled one-shot speech from conversation and respect quiet hours.
- Keep the demo opt-in behind challenge, expiring single-use admission and rate, time, turn and spend ceilings. Disable household tools, archives, profiles and durable dialogue. Bound abuse separately. Validate actual sample counts and anonymous denial paths before enabling any public route. Test through a headless protocol client.
- Instrument receipt through socket write with monotonic timings and opaque per-run IDs. Apply the [scorecard](SCORECARD.md) to per-turn field completeness, abort, Pi load and audible answer timing. Keep credential material, input/output content and permanent identifiers out of diagnostics. Use only labeled, synthetic test inputs for exports. [Measurement rules](MIGRATION.md#measurement-contract) distinguish stage estimates from acoustic outcomes.

## Source and release policy

| Source | Disposition |
|---|---|
| Pinned `fork/ai-robot`, `d1aba69b` | Root MIT license. Preserve upstream copyright and permission text for permitted code and test ports. Select Hungarian endpoint rules, phrase learning, segmentation, robot effects, story policy, home/transit formatting, voice decisions and regression cases after per-file review. |
| Separate `feat/web-demo` at `8340af0f` | Reference admission, budget, provider and privacy behavior. Audit licensing independently and confirm actual deployment. A selectable duration in hello needs packet-level proof. |
| Legacy application, data and package | Rewrite transport, auth integration, session ownership, effects, storage, ingress and add-on packaging. Drop per-connection executors, unbounded queues, hot copies, unused plugin catalogs, alternate transports and obsolete bridge infrastructure. |
| Other dependencies | SV-003 records exact distribution rights and notice requirements for native Opus bindings, Silero, ONNX, speaker weights and training provenance, Azure SDK, gateway, prompts, media, fonts and UI. A root license does not license external weights or provider output. Replace or isolate unresolved items. |

Phase 1 retains household isolation and tested quotas. The deployment bundle owns a private Supervisor ingress listener, versioned Cloudflare host/path allowlist, isolated demo origin and prior route/image references. Switch the approved HTTPS/WSS bundle and writer together. Keep the archived legacy route bundle for full rescue. Later product work may add tenant administration, fleet enrollment, signing and revocation services and managed scaling. Keep principal and repository interfaces scoped now. Avoid requiring a product control plane, gateway replacement, new hardware or barge-in for this release.
