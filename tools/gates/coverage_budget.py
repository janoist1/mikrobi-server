"""Apply independent statement and per-module branch floors to coverage.py JSON."""

import json
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TypedDict, cast

from tools.gates.inventory import PACKAGE, ROOT, inventory
from tools.gates.source import module_name


class CoveragePolicy(TypedDict):
    statement_min: int | float
    branch_min: int | float
    branch_modules: list[str]
    critical_patterns: list[str]


def counts(summary: dict[str, int], kind: str) -> tuple[int, int]:
    if kind == "statement":
        hit, total = summary["covered_lines"], summary["num_statements"]
    else:
        hit, total = summary["covered_branches"], summary["num_branches"]
    if type(hit) is not int or type(total) is not int or not 0 <= hit <= total:
        raise ValueError(f"invalid {kind} coverage counts")
    return hit, total


def check(label: str, hit: int, total: int, minimum: int | float) -> None:
    if total == 0:
        raise ValueError(f"{label}: zero denominator")
    if hit * 100 < minimum * total:
        raise ValueError(f"{label}: {hit}/{total}, requires {minimum}%")
    print(f"PASS {label}: {hit}/{total} ({hit / total:.2%}), requires {minimum}%")


def branch_targets(settings: CoveragePolicy, authored: dict[Path, dict[str, int]]) -> set[Path]:
    registered = {Path(path) for path in settings["branch_modules"]}
    expected = {
        path
        for path, summary in authored.items()
        if any(
            fnmatchcase(module_name(path), pattern)
            or fnmatchcase(module_name(path), pattern + ".*")
            for pattern in settings["critical_patterns"]
        )
        if counts(summary, "branch")[1]
    }
    if missing := expected - registered:
        raise ValueError(f"unregistered critical branch modules: {sorted(map(str, missing))}")
    if not registered or not registered <= authored.keys() or not settings["critical_patterns"]:
        raise ValueError("branch targets must be existing authored files with critical patterns")
    if len(registered) != len(settings["branch_modules"]):
        raise ValueError("duplicate branch target")
    return registered


def evaluate(report_path: Path, settings: CoveragePolicy) -> dict[str, list[int]]:
    for floor, required in ((settings["statement_min"], 85), (settings["branch_min"], 90)):
        if type(floor) not in (int, float) or not required <= floor <= 100:
            raise ValueError(f"coverage floor must be a finite number from {required} to 100")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report["meta"]["branch_coverage"] is not True:
        raise ValueError("coverage report did not enable branch measurement")
    summaries = {
        Path(filename).relative_to(ROOT) if Path(filename).is_absolute() else Path(filename): cast(
            dict[str, int], data["summary"]
        )
        for filename, data in report["files"].items()
    }
    authored = {
        path for path in inventory() if path.is_relative_to(PACKAGE) and path.suffix == ".py"
    }
    if summaries.keys() != authored:
        raise ValueError("coverage report differs from authored statement inventory")
    targets = branch_targets(settings, summaries)
    if any(summary["excluded_lines"] for summary in summaries.values()):
        raise ValueError("coverage report excluded authored lines")
    hits, total = map(sum, zip(*(counts(summaries[p], "statement") for p in authored), strict=True))
    check("authored statements", hits, total, settings["statement_min"])
    evidence = {"statements": [hits, total]}
    for path in sorted(targets):
        hit, total = counts(summaries[path], "branch")
        check(f"branches in {path}", hit, total, settings["branch_min"])
        evidence[str(path)] = [hit, total]
    return evidence
