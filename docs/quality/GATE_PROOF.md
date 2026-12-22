# SV-049 server gate proof

## Reservation and environment

The quality owner pulled SV-049 forward from SV-004 and SV-058 for offline gate work. The final fix pass reserves `tools/gates/`, `pyproject.toml`, `uv.lock`, synthetic gate tests, and gate and task ownership documentation. Server base `a4aaca0`, paired firmware base `961e840`, proposed wire revision `v1.0-draft3`. PR-028 owns the executable schema and its digest. The smoke package defines no service or wire contract.

Both runs use CPython 3.12.12 and uv 0.9.13. PyYAML 6.0.3 (MIT) replaces workflow text matching. The pytest-socket 0.7.0 (MIT) dependency was removed after the process-level guard took ownership of Python socket entry points at collection. The bootstrap requirements gained the published Linux ARM64 wheel digest for the existing uv release (MIT OR Apache-2.0). The approved license and wheel inventory includes mypy's bundled typeshed and PSF notices and librt's PSF terms. The approved GitHub Actions use MIT. See the [dependency approvals](dependencies.toml).

## Second-pass negative checks

The permanent cases are in `tests/test_quality.py`. Other replays used the locked tools, the actual workflow evidence command and an isolated checkout with synthetic mutations.

| Finding | Negative check and result |
|---|---|
| H1 · Workflow references | Flow-style and quoted `uses` keys with unapproved actions failed, including an unapproved full SHA and an entry followed by a duplicate approved key. An approved action configured with a branch name still failed the full-SHA check. |
| H2 · API ownership | `ruff check --select TID251 --ignore-noqa` rejected aliased `os.system` with an inline suppression, `asyncio.open_connection`, a direct `create_subprocess_exec` import and imports of subprocess, socket and importlib. An exact owned-path exception passed. |
| H3 · Critical initializers | Synthetic branch reports for `sessions/core/__init__.py` and `sessions/abort/__init__.py` each failed without registration. A registered 1/2 branch result failed the 90% floor. A branchless `sessions/core/types.py` needed no branch target. |
| M1 · Host validation | A socket connect using `127.0.0.1%fixture.invalid` failed in the pre-resolution guard. Numeric-only DNS probes also rejected abbreviated IPv4, scoped IPv6 and invalid ASCII bytes. Reverse DNS of loopback failed and the loopback exchange passed. |
| M2 · Applicable notices | `linuz:LICENSE` failed declaration validation. A valid Mac-only selector failed verification for an installed Linux package with no applicable notice. The matching Linux notice passed when its bytes matched the approved digest. |
| M4 · Inventory | `python -m tools.gates.source` rejected synthetic `web/client.mts`, `services/gate.pyx` and `scripts/check.zig`. An add-on `.dockerignore`, `py.typed` and an inventoried Opus fixture under `tests/fixtures/` passed. The permanent checks still reject a 601-line packaging hook and CR-only input. |
| M5 · Evidence | Replaying the workflow evidence check with `run.json` and an unrelated JSON file failed because `server.json` was missing. With both required files present, the check passed and the archive paths named only those two files. The test evidence writer also requires the expected numeric report fields. |
| M6 and W0 · Named tests | `python -m tools.gates.run_tests` failed collection after both the state-machine test and its property registration were removed. The gate passed with 15 tests and a false `skipif`. Actually skipping the named loopback test failed the gate. |
| M7 · Implicit initialization | A package initializer importing a second component that in turn imported the package's separately owned child failed with a component cycle. |
| Low · Interrupted lock | `tools/ci.sh --fast` refused a live lock holder. After SIGKILL of the holder, the same command passed using the same lock file. Recovery for old lock directories is in [QUALITY](../QUALITY.md#running-and-maintaining-the-server-gate). |

Earlier replays for stale coverage, disabled measurement, dependency lock integrity, type errors, property example floors and partial staging remain relevant. The current full gate exercises fresh coverage and the permanent regressions. Use the existing [quality limits](../QUALITY.md#running-and-maintaining-the-server-gate) when extending the gate.

## Final-pass negative checks

The permanent regressions run from `tests/test_quality.py` and `tests/test_gate_smoke.py`. Source snippets for the import policy are parsed without execution.

| Review finding | Negative check and result |
|---|---|
| H1 and Low · Import ownership | A component declaration failed to grant `asyncio.streams.open_connection`, `os.execv`, `os.spawnv`, SMTP, FTP or `runpy`. Process, socket, HTTP, URL request, dynamic import, native loading and multiprocessing imports also failed. An exact network grant passed for its file and failed for its neighbor. The network grant could not authorize process or dynamic imports. Broad `asyncio`, `asyncio.streams` and `os` grants failed catalog validation. |
| M1 · Coverage finalization | The real pytest-cov report path raised each of `CoverageWarning` and `CovReportWarning` and exited nonzero. Removing both category-specific filters in a temporary config restored exit zero in each probe and failed both regression assertions. |
| M2 · SPDX and notices | The parser rejected `OR`, an incomplete conjunction and invalid token order. A valid nested expression passed. A workflow action with a missing or blank notice failed. |
| M3 · Pass counts | Both the pytest session and the parent evidence validator rejected a run with 18 collected and only four passed. The parent rejected zero counters, impossible property counts and an example count below 200. The current skip allowance is zero. |
| M4 and M6 · Executable inventory | An extensionless production Python entry point failed inventory. A 601-line shebang script and a 601-line executable without a shebang each failed the size check under contracts, shared fixtures and task-local fixtures. |
| M5 · Critical branch paths | Unregistered reports with 1/2 branches failed for `sessions/core.py`, `providers/cancel.py` and the corresponding package initializers. A registered 1/2 branch result still failed the 90% floor. |
| W0 · Provenance, fixtures and properties | Owned provenance metadata and 601-line synthetic data in task fixtures passed inventory. Unclassified roots still failed. The smoke suite discovered both cases of an unregistered parameterized property, and the example-floor regressions rejected counts below 200. |
| Low · Test namespace | Strict mypy accepted the same `test_smoke.py` basename in `tests/sv_004/` and `tests/sv_005/` in one invocation. |
| SV-003 · Runtime provenance | The installed gate follows locked runtime dependencies and activated extras across platforms. Direct wheels and explicit transitive records require verified `use` with matching SPDX terms under `policy` or owner approval. An unlisted transitive can use the wheel policy when its entire license expression is permissive. Held Windows-only colorama fails on the host. [Evidence](../evidence/SV-003.md) |
| SV-003 · Ledger distribution field | Every ledger record states its wheel or an empty value. Without the check a hold for the permissive transitive `attrs` passed when the field was absent or misspelled. `test_hold_without_its_distribution_is_rejected` covers both and an empty value under a runtime wheel's ID. [Evidence](../evidence/SV-003.md) |
| SV-004 · Runtime imports | The component catalog gained the exact event-loop, signal, clock, `sys.argv` and hard-exit members that `mikrobi.runtime` uses. Descriptor members, `logging`, `sys` and `threading` are exact-file grants for diagnostics. `tests/sv_004/test_import_policy.py` rejects whole-module and neighboring imports even when a component declares them, rejects the web server outside `mikrobi.runtime.health`, and rejects aliased, star, nested, dotted, re-exported and module-object forms of a granted capability, also for a package initializer. Two older tests now set their own runtime requirements and branch targets instead of relying on an empty project. [Evidence](../evidence/SV-004.md) |
| SV-004 · Bundled notices | The dependency gate verifies the digest and canonical license of each `bundled` record and requires the recorded notices to equal the tracked ones in the image context. `tests/sv_004/test_packaging.py` rejects an absent, empty, changed or misplaced notice, one behind a link at any level, an unrecorded or untracked file, an invalid expression and a license outside policy, and requires the utf8_range record for protobuf. The inventory uses the same link rule. The installed check runs as a module so that it can share that rule. The image smoke requires every recorded notice. [Evidence](../evidence/SV-004.md) |
| SV-005 · Hash imports | The component catalog gained exactly `hashlib.sha256` and `hmac.compare_digest`, which `mikrobi.identity` needs for constant-time digests. `tests/sv_005/test_import_policy.py` rejects both whole modules and other members even when a component declares them. An older coverage test now names its own branch target instead of relying on the smoke module being the only one. [Evidence](../evidence/SV-005.md) |
| SV-061 · Private snapshot files | Added exact descriptor, locking, mode and replacement members for the identity file adapter. `test_storage_capabilities_are_file_scoped` failed at grant validation before registration. It denies the neighbor access to replacement, sync and locking, and denies whole-module access even in the adapter. |
| SV-061 · Multiple adapters | The runtime-only fixture supplied unrelated grants for absent files and assumed a single adapter repository-wide. Its 22 failing cases now use the runtime subset for the fixture and exact diagnostics list. The component-denial cases still enumerate every grant. `test_storage_capabilities_are_file_scoped` pins the separate migration list. Production still validates the full inventory. |
| SV-006 · Mailbox lock | The component catalog now admits exactly `threading.Lock` for declared imports. The mailbox needs a mutex before scheduling a loop wake. The existing whole-module grant stays exclusive to diagnostics. `test_only_declared_lock_member_is_available` failed without the entry and rejects an undeclared lock, the whole module, thread creation and the global exception hook. [Evidence](../evidence/SV-006.md) |
| SV-058 · Verified WSS | The parent generates a one-day loopback certificate with OpenSSL inside the disposable run directory. The guarded child still denies subprocesses. `test_gate_provisions_verified_tls` failed without provisioning and checks a verified in-memory handshake. `test_verified_wss` uses the same contexts for both servers. |
| SV-011 · Native Opus | The audit hook blocked the real binding. Only `src/mikrobi/media/codec/opus.py` has the selected binding imports and may load the exact Homebrew library or Linux `libopus.so.0`. The Linux test resolver uses that soname for Opus to avoid spawning discovery tools. `test_binding_grant_is_file_scoped` and `test_native_load_is_file_and_library_scoped` caught grants to a neighbor and a widened library name. Mandatory `test_stream_history` uses the real library. Missing libopus fails the run. [Evidence](../evidence/SV-011.md) |
| SV-011 · Review 1 | Supersedes the soname lookup above. The guard checks the installed library and notice before collection and passes the resolved file to the binding. Hosted gates use the ARM64 add-on base and pinned Debian package. `test_hosted_codec_uses_reviewed_build`, `test_debian_opus_checks_the_installed_package` and `test_changed_installation_is_denied` reject pin or file drift. `test_native_load_is_file_and_library_scoped` now emits real audit events and failed when the hook ignored native loads. |
| SV-019 · Required properties | Registering two more properties broke the fixed count of two in `test_skips_and_inconsistent_test_evidence_fail`. The fixture now supplies every required property so its skip assertion still isolates skips. It also checks that one fewer property fails. Production thresholds are unchanged. |
| SV-052 · Joining task | The component catalog now admits exactly `asyncio.current_task` for declared imports. A worker lease compares the cancel requests of its joining task to tell its own expiry from any other cancellation. `test_only_declared_task_lookup_is_available` failed without the entry and rejects an undeclared lookup, the whole module and task enumeration. [Evidence](../evidence/SV-052.md) |
| SV-052 · Short-job threads | The component catalog now admits exactly `concurrent.futures.ThreadPoolExecutor` for declared imports. ARCHITECTURE rule 3 asks for separate bounded executors, and the worker pool owns one of `short_slots` threads. `test_only_declared_thread_pool_is_available` failed without the entry and rejects an undeclared pool, the whole module and process pools. [Evidence](../evidence/SV-052.md) |
| SV-011 · Native Opus | The audit hook blocked the real binding. Only `src/mikrobi/media/codec/opus.py` has the selected binding imports and may load the exact Homebrew library or Linux `libopus.so.0`. The Linux test resolver uses that soname for Opus to avoid spawning discovery tools. `test_binding_grant_is_file_scoped` and `test_native_load_is_file_and_library_scoped` caught grants to a neighbor and a widened library name. Mandatory `test_stream_history` uses the real library. Missing libopus fails the run. [Evidence](../evidence/SV-011.md) |
| SV-011 · Review 1 | Supersedes the soname lookup above. The guard checks the installed library and notice before collection and passes the resolved file to the binding. Hosted gates use the ARM64 add-on base and pinned Debian package. `test_hosted_codec_uses_reviewed_build`, `test_debian_opus_checks_the_installed_package` and `test_changed_installation_is_denied` reject pin or file drift. `test_native_load_is_file_and_library_scoped` now emits real audit events and failed when the hook ignored native loads. |
| SV-019 · Required properties | Registering two more properties broke the fixed count of two in `test_skips_and_inconsistent_test_evidence_fail`. The fixture now supplies every required property so its skip assertion still isolates skips. It also checks that one fewer property fails. Production thresholds are unchanged. |
| SV-012 · Text normalization | The component catalog now admits exactly `unicodedata.normalize` for declared imports. Phrase ranking needs NFC before it removes duplicates. The dynamic SDK import and `threading` are exact-file grants for the worker-side adapter. `tests/sv_012/test_import_policy.py` rejects the whole module, `unicodedata.lookup` even when declared, an undeclared owner and both adapter grants in a neighbor file. |
| SV-012 · Speech SDK terms | The package gate knew only SPDX licenses. `LicenseRef-Microsoft-Speech-SDK-1.53.2` is now accepted for `azure-cognitiveservices-speech` alone, and that package may use no other expression. The unchanged runtime check still demands an `approved` ledger record. `test_sdk_terms_are_accepted_for_this_package_only` failed when the reference was open to all packages or merely added to the permissive set. `test_sdk_needs_the_owner_decision` rejects a policy approval, a hold, another version and other terms. The reference also holds for one version and one `LICENSE.md` digest only. |
| SV-012 · Speech SDK library | The test guard blocked the native library. It now holds one verified library per adapter file, so only `src/mikrobi/providers/asr/azure.py` may load the core library of the pinned wheel. Before collection it compares the version and the digest of every native file in the package. `test_native_load_is_file_and_library_scoped` failed when either adapter could load either library. `test_changed_sdk_is_not_loaded` covers another version and a changed or added file, also in a subfolder. Python files of the wheel are covered only by its hash at install. |
| SV-012 · Speech SDK network | **The Python network guard does not see the SDK's native sockets.** In a review run a started recognition reached a loopback listener without a `socket.connect` audit event. The guard therefore checks each SDK function that Python looks up by name (`ctypes.dlsym`). It admits only the ones that configure a recognizer or feed its input and refuses the rest, including every start, connection and synthesizer. `test_real_recognition_cannot_start` fails without this block, and the import smoke fails if `build` starts a recognition. Both are required tests. The block does not cover a function pointer that was obtained in another way, or network use inside an admitted function. A test that needs a started recognizer must run in an isolated runner with a loopback-only network. |
| SV-012 · Speech extra | `tools/ci.sh` installs the `speech` extra in both syncs. Without it the installed gate reported both packages as missing. The real extra broke 18 cases in `tests/sv_003/test_provenance.py` whose synthetic records do not cover it. Their fixture now removes that extra and nothing else. `test_sdk_stays_out_of_the_image` rejects an extra in the Dockerfile, also on a continued line, and `test_changed_lock_is_refused` another version, another digest or the return of certifi. |
| PR-017 · Interoperability stage | New last stage of `tools/ci.sh`, the only one whose tests may start processes. Hosted CI runs it as its own job, so `ci.sh` has the modes `--server` and `--interop`, and without a mode it runs both. `test_hosted_jobs_cover_the_whole_gate` fails if a mode loses its stage. An audit hook keeps the test process and the server on loopback. It does not see the C++ robot, whose own flag has to allow any other address. `check_gate.py` proves the failures: both wrong digests, wrong revision of either kind, missing checkout, a firmware with other vectors, a replaced program, a robot that crashes or reports nothing, a server that ends early. `actions/cache` is approved at the revision the firmware repository uses. |

## Results

Gate Python measured by `wc -l tools/gates/*.py` went from 940 to 939 lines. The offline scenario was the synthetic smoke suite on uncommitted work based on `a4aaca0`. Cold, warm, tool, greeting and automatic-resume timings, percentiles and frozen-baseline deltas are unavailable for this gate-only work.

- **macOS ARM64.** `LC_ALL=C tools/ci.sh` passed. Ruff and strict mypy covered 16 files. Pytest passed 42/42 with zero failures, 4/4 statements, 2/2 smoke branches and 200 generation-phase examples for each of four properties.
- **Linux ARM64.** `LC_ALL=C tools/ci.sh` passed with the same counts in a disposable `python:3.12.12-slim` Docker container pinned to `sha256:f3fa41d74a768c2fce8016b98c191ae8c1bacd8f1152870a3f9f87d350920b7c`. The inventoried working-tree snapshot used the original Git base, a fresh virtual environment and empty caches. The container installed uv with `pip install --require-hashes`.
- **Dependencies.** Both runs verified 18 installed third-party wheels from 19 lock approvals. The already-locked packaging 26.4 wheel (Apache-2.0 OR BSD-2-Clause) became a direct development dependency. Its version, artifact and approved notices stayed the same.

## Fourth-review closing pass

The SV-049 closing pass uses the same base and interface revision. Its reserved paths are `tools/gates/{source,network,run_tests,test_policy,coverage_budget}.py`, `pyproject.toml`, `tests/test_quality.py`, `docs/QUALITY.md` and this proof. Gate Python grew from 939 to 999 lines. Pytest configuration gained one line. The pass changed no dependencies or licenses.

| Finding | Regression evidence |
|---|---|
| H1 · Capability ownership | The TaskGroup-to-loop fixture rejects calls and literal lookups for all 13 named methods and accepts exact-file grants. Synthetic audit events from a production frame reject socket connect, subprocess, exec, spawn and system. The existing loopback exchange passes. Review and the audited test run cover indirect access within the documented limits. |
| M1 · Test omissions | Real pytest collection rejects both a module-level `importorskip` and a test deselected with `-k`. Neither invocation writes passing evidence. |
| M2 · Task-local tests | A single pytest collection discovers both synthetic `tests/SV-004/test_smoke.py` and `tests/SV-005/test_smoke.py` files. |
| M4 · Coverage floors | Both floors reject NaN, infinities, values outside 0–100 and booleans. The quality minima still apply. |

`LC_ALL=C tools/ci.sh` passed on macOS ARM64 and in a new Linux ARM64 container derived from the same pinned Python base above, with Git installed, hash-verified uv, a shallow snapshot at `a4aaca0`, and empty project caches. Both runs passed 48/48 tests with zero failures, 4/4 statements, 2/2 smoke branches and at least 200 generated examples for each of four properties. Product timing percentiles and frozen-baseline deltas are unavailable for this offline scenario. Hosted CI and different-model approval remain open.

## Fifth review at the W0 exit

A different model checked the closing pass on `23a0218`. The fourth-review findings are fixed or tracked below. It found three ways for ordinary code to pass a gate it should fail. `tests/test_gate_policy.py` holds the regressions and fails on the gates of that revision.

| Finding | Fix and regression |
|---|---|
| H1 · Unlisted loop methods | `getnameinfo`, `sock_sendall`, eight other network methods, reader and writer registration and the two pipe methods need an exact grant. `test_every_loop_method_is_classified` fails when a public loop method is neither a capability nor listed as harmless. |
| H2 · Skipped subtests | A skip is final for its test ID, also when the enclosing test passes. `test_a_skipped_subtest_fails` runs both variants through pytest. |
| H3 · Properties in fixtures | The example minimum applies during setup, call and teardown and on every thread. A property run without generation statistics counts as zero. `test_properties_count_in_every_phase` runs 2 and 200 examples in each phase, `test_explicit_examples_alone_fail` covers runs that generate nothing. |

| Round | Reviewer model | Score |
|---|---|---|
| 1 to 4 | gpt-6.3-astra | 6/10, 7/10, 7.5/10 and 7.5/10, changes requested |
| 5 | gpt-6.3-astra | 7.5/10, changes requested at `23a0218` |
| 6 | gpt-6.3-astra | 8.5/10, changes requested at `ef83d8b`. Two High: worker threads and explicit examples escaped the H3 fix. |
| 7 | gpt-6.3-astra | 8.5/10, changes requested at `622d4a2`. One High: a valid property that spans two phases was refused. |
| 8 | gpt-6.3-astra | 9.5/10, approved at `2ec2ed3` |

The author model of SV-049 is `gpt-6.1-sol`. Claude Opus 5.6 wrote the fifth-review fixes.

## Several test children

One child ran the whole suite and came close to its 180 second limit on the hosted runner. The gate now splits the suite by folder. The limit, the thresholds, the network guard, the environment and the plugins are unchanged, and so is the evidence file format. The regressions are in `tests/test_gate_policy.py`. The fake children there replace only the spawn, which the audit hook denies inside a test. Real children were probed as described in the [evidence](../evidence/SV-SHARDS.md).

| Refused | Regression |
|---|---|
| A child that collects nothing | `test_the_children_must_equal_the_full_collection`, case `collected no tests`. Pytest itself also exits 5. |
| A child that fails, dies or reaches its limit | `test_a_failed_child_shows_its_output_and_last_test` for the collection, a group and an unlisted folder. It also requires the pytest output, the exit status and the last started test. |
| A missing coverage or report file | `test_a_child_without_a_report_fails` with exit status 0 |
| A test in no child, or one outside the full collection | `test_the_children_must_equal_the_full_collection`, cases `differ from the full`. `test_unlisted_folders_run_alone_after_the_groups` covers a folder that no group lists. |
| A test in two children | `test_the_children_must_equal_the_full_collection`, case `more than one child`, and `test_the_groups_must_be_disjoint_and_current` for a folder listed twice, an empty group and a stale entry |
| A skipped test or one without a pass | `test_a_skipped_subtest_fails` in the child, case `tests did not pass` in the parent |
| A required test or property outside the union | `test_the_union_needs_every_required_test`. The full collection still checks the registry and the kind of each property before any test runs. |
| Unusable coverage data or a coverage warning in the parent | `test_unusable_coverage_data_and_report_warnings_fail` |

Each child imports the empty package initializer `mikrobi` once, because coverage.py refuses a run that never imports the measured package and two gate test files do not. A suite that measures nothing still fails the combined statement floor.

## Open items

| Follow-up | Owner | Suggested task |
|---|---|---|
| Dirty-evidence hashing | SV-049 CI owner | Bind dirty-run evidence to the allowlisted source and fixture inventory with a reproducible snapshot digest. Until then, review local evidence against the owner's exact snapshot. |
| Hypothesis private-API compatibility | SV-065 server quality tests owner | Qualify Hypothesis upgrades with end-to-end generation and state-machine probes, and migrate to a supported statistics interface when available. |
| Generated wheel inventory | SV-003 rights owner with SV-049 CI owner | Generate mechanical lock and platform inventory updates while retaining human license and notice approvals. Review legacy license terms against the verified notice text. |
| Secondary notice completeness (review 4 M3) | SV-003 rights owner | Reconcile installed `License-File` metadata and independently review bundled notices, including coverage, mypy typeshed and librt's PSF terms. |
| Required property registry | SV-065 server quality tests owner | A change that removes a state machine together with its declaration passes. Compare the registry with the previous revision or a reviewed inventory. |
| Critical coverage registration (review 4 M5) | SV-065 server quality tests owner | Pin implemented writer-fencing and provider cancellation modules and reject blank patterns. |
| Task-local Opus fixtures (review 4 Low) | First task that adds one | Add a narrow Git ignore exception for approved synthetic Opus files in task-local fixture directories. SV-020 needed none, its packets are inline bytes. |
| Action notice identity (review 4 Low) | SV-003 rights owner with SV-049 CI owner | Review declared notice text against each pinned action and consider binding approved notice digests. |
| Same-owner cycles (review 4 Low) | SV-049 CI owner with SV-065 session owner | Refine component boundaries as modules land and review cycles within each owner. |
| Pure standard-library imports | SV-049 CI owner with SV-004 runtime owner | Review a module-level policy for pure utilities and retain member grants for mixed-capability modules. |
| Hosted enforcement and review conventions | Repository owner with SV-049 CI owner | Require the hosted job on protected branches, protect approval manifest and gate changes, and record independent approval and deliberate-break evidence. Consider a maintained workflow and shell validator and a staged-tree hook. |
| Native test isolation and release qualification | SV-058 harness and SV-051 package owners | Qualify isolated native integration and ARM64 add-on smoke gates. SV-004 retains the runtime baseline decision, SV-065 owns real coverage targets, PR-017 owns conformance after PR-028, and SV-064 owns the fleet gate. |

Undo uses the owner's pre-pass snapshot for `tools/gates/`, the gate config and lock, the smoke tests and quality documentation. Rebuild the ignored local environment and evidence from that snapshot. This pass did not exercise the undo.
