# SV-SHARDS evidence · Test gate in several children

Small gate task without a card, part of the hosted gate work. Base `4f0d0b0`. No prerequisites, contract, wire, dependency, license or notice changes. Owns `tools/gates/{run_tests,test_policy}.py`, `tests/test_gate_policy.py`, one test in `tests/test_quality.py`, the test gate paragraphs in [QUALITY](../QUALITY.md) and [GATE_PROOF](../quality/GATE_PROOF.md).

## Measurement

Both are single complete runs of the test gate at `nice -n 10` on the same shared Apple silicon Mac with 10 cores and a load average between 4 and 6. Hosted times are not measured yet.

| | Before | After |
|---|---|---|
| Wall time | 104.3 s | 42.2 s |
| Longest child | 104.3 s | 31.2 s in pytest |
| Tests passed | 2,539 | 2,562, which is the same 2,539 and 23 new cases of this task |

The run before had a cold mypy cache: `test_demo_principal_is_no_device_principal` waited 13.5 s without using the CPU. In `tools/ci.sh` the mypy stage fills that cache first, so the fair figure before is about 91 s.

| Folder | Before, seconds | Placement |
|---|---|---|
| `pr_005` | 30.3 | Group 1, alone in it |
| `sv_005` | 29.1, of which 13.5 cold cache | Group 2 with `sv_006`, `sv_011` and `sv_061`, 16.4 s |
| `pr_016`, `sv_023`, `pr_002`, `test_gate_policy.py`, `sv_019`, `pr_028`, `test_gate_smoke.py`, `sv_003`, `sv_022`, `sv_004`, `sv_001`, `pr_001` | 28.9 together | Group 3, 28.0 s |
| `sv_014` | 1.0 | Unlisted: 20 ms timers of the real loop |
| `sv_058` | 3.0 | Unlisted: a virtual clock beside real loopback sockets and TLS |
| `test_quality.py` | 3.6 | Unlisted: 1 s limits on loopback sockets |

No test spawns a process, because the guard denies it. `sv_004` uses a virtual clock and `sv_006` uses threads without a time limit, so both are in groups. The next folder without real time belongs in group 2.

## Acceptance

| Criterion | Proof |
|---|---|
| Parallel groups, then the others one at a time | `test_unlisted_folders_run_alone_after_the_groups` |
| Union equals one full collection | A `--collect-only` child lists the suite with today's registration checks. `merge_outcomes` requires set equality with it and no repeats. |
| Combined coverage | One child and three children over `sv_014`, `sv_019` and `sv_022` gave the same 2,353 of 3,087 statements and 651 of 910 branches. |
| Refusals and failure output | Table in [GATE_PROOF](../quality/GATE_PROOF.md#several-test-children) |

Real children on a temporary folder, removed afterwards, were refused and named the last started test: `os._exit(0)`, `os.abort()` with exit -6, a skip, a failing assertion with its pytest output, no tests with exit 5, and a hang in a test. A hang during collection reports `none`. The limit was 3 s for the two hangs.

## Deliberate breaks

Each break was made in the production gate, went red in `tests/test_gate_policy.py` and was restored.

| Break | Failing test |
|---|---|
| One worker, or unlisted folders inside the pool | `test_unlisted_folders_run_alone_after_the_groups` |
| An unlisted folder dropped | `test_unlisted_folders_run_alone_after_the_groups` |
| Empty child, repeated test, difference or missing pass accepted | The matching case of `test_the_children_must_equal_the_full_collection` |
| Required test or property not checked | `test_the_union_needs_every_required_test` |
| Overlapping, empty or stale groups accepted | The matching case of `test_the_groups_must_be_disjoint_and_current` |
| Exit status, limit or output of a failed child ignored | `test_a_failed_child_shows_its_output_and_last_test` |
| Reports not required | `test_a_child_without_a_report_fails` |
| Coverage warnings ignored in the parent | `test_unusable_coverage_data_and_report_warnings_fail`, added after this break survived |
| Skips accepted by the policy | `test_a_skipped_subtest_fails` |

## Commands and open items

`.venv/bin/python -m tools.gates.run_tests`, `-m tools.gates.source`, `-m tools.gates.python_checks lint` and strict mypy on the changed files passed. Statements were 3,580 of 3,601. `tools/ci.sh` was not run, the coordinator owns it and the hosted run.

- Hosted wall time per child is open until the first hosted run (SV-049). The gate prints it.
- Folders of tasks in flight run alone until their task lists them in a group.

Undo by restoring the owned files from the base revision. The undo was not exercised.

## Review

See the approval below

## Follow-up: counts in the evidence test

`test_skips_and_inconsistent_test_evidence_fail` used 18 tests as its valid sample. The number of required tests passed 18 when several tasks landed together, so the sample itself became invalid. It now comes from `REQUIRED_TESTS`. The rejected samples and the checked rule are unchanged.

## Approval

Author Claude Opus 5.6, approved revision `36250b7`. The coordinator ran the full gate.

| Round | Reviewer model | Result |
|---|---|---|
| 1 | Claude Opus 5.6 (fresh context, same model as the author) | SCORE 9/10 - APPROVE |
| 2 | Claude Sonnet 5.6 | SCORE 8/10 - APPROVE |

Open Medium and Low items. This task owns them until PR-029 fixes or reassigns them.

- [Medium] tools/gates/run_tests.py:155 (`run_child` environment) - The parallel children share one writable cache, `ROOT/.hypothesis`. Hypothesis 6.148 writes `.hypothesis/constants/<hash>` with a plain `write_text` (truncate, then write), and an empty file parses as a valid, empty constant pool. - Scenario: on a hosted runner the cache is always cold and three groups start their properties together. A child that read
- [Low] tools/gates/run_tests.py:162 - `require_reports` is skipped for the collection child (`if status == 0 and paths`). - Scenario: a test module that calls `os._exit(0)` at import prints `PASS collection (full collection)`, and the gate then stops with a bare `No such file or directory: .../collection/tests.json`. It is red (exit 1), but the output of that child and the reason are lost, contrary to point 5 of the b
- [Low] tools/gates/run_tests.py:28 (`GROUPS`), docs/QUALITY.md:32 - The order inside a group matters and nothing says so. Pytest runs the folders in the listed order, and `sv_004` after a folder with async tests goes red on an event loop that is left unclosed (`ResourceWarning: unclosed event loop`). - Scenario: `sv_019` then `sv_004/test_service.py`, or `sv_022` then `sv_004`, exits 1. `sv_004` then either of them ex
- [Medium] tests/test_gate_policy.py:165 - FakeChildren replaces the whole child, so `run_pytest`/`Child` has no regression. Deleting the `started` write (run_tests.py `pytest_runtest_logstart`) leaves all 34 tests of the file green, because the fake writes that file itself. A later edit can silently lose "name the running test" (brief item 5). - Unit-test `Child.pytest_runtest_logstart`, or run `run_pytest` in-process
- [Low] tools/gates/test_policy.py:154 - The shard rules have no direct test: `whole=False` for the collection child, and dropping `required - self.examples.keys()` in a child, both leave the file green. The parent union check still refuses both cases, so the gate is not weaker. - One pytester case for each, or note the redundancy.
- [Low] tools/gates/run_tests.py:214 - No test merges two real data files; only the author's manual comparison (which I repeated) shows that all children are combined. A partial merge lowers coverage but could stay above the floors. - Combine two small real data files and assert both appear.
- [Low] tools/gates/run_tests.py:187 - On a timeout, pytest -q has not yet printed earlier failures. Probe: fail, pass, hang printed only `F.` and the name of the hanging test; the failing test's name and traceback are lost. Same limitation as before. - Optionally add `-rf` with per-test failure printing, or record failed ids beside `started`.
- [Low] tests/conftest.py:12 - Hypothesis `deadline=500` is a real-time limit that applies to grouped folders too, and `test_gate_policy.py` (grouped) has 5 s waits. Three concurrent children on a slow runner could turn this red (fail closed, never green). - Watch the first hosted runs; QUALITY.md's "depends on real time" rule could name generous safety bounds as allowed.

## Approval of SV-049-COUNTS

Author Claude Opus 5.6, approved revision `f47d230`. The coordinator ran the full gate.

| Round | Reviewer model | Result |
|---|---|---|
| 1 | Gemini Neon (High) | SCORE 9/10 - APPROVE |

Open Medium and Low items. This task owns them until PR-029 fixes or reassigns them.

- [Low] tests/test_quality.py:107 - No negative sample isolates the `outcomes["passed"] < len(REQUIRED_TESTS)` floor in `validate_test_counts` (`tools/gates/run_tests.py:255`). - Removing `or outcomes["passed"] < len(REQUIRED_TESTS)` from `validate_test_counts` leaves `test_skips_and_inconsistent_test_evidence_fail` green because `dict.fromkeys(evidence, 0)` still fails `count <= 0`, `passed: 4` still fails `collected
