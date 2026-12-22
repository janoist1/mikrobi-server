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

Pending different-model review
