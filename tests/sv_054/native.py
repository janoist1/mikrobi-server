"""Offline measurement of the full envelope: loopback sockets, TLS and a killed child.

Run `python -m tests.sv_054.native [runs]`. It is separate from the pytest
environment, which denies processes. The injected load leaves room for the
operating system's own lateness. A run outside the envelope is counted, shown
and repeated, and never judged.
"""

import ssl
import sys
from collections.abc import Callable
from dataclasses import replace
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from mikrobi.providers.cancel.report import Report
from tests.sv_054.bench import Loop
from tests.sv_054.scenario import Case, Fault, cuts_itself, judge
from tests.sv_054.test_cooperative import ALL, CONTAINED
from tests.sv_054.wire import judge_wire
from tools.gates.run_tests import prepare_loopback_tls

type Measure = Callable[[int, int], tuple[Report, Loop]]
LOADS = {"idle": (0, 0), "worst": (17_000, 9_500)}


def plain(case: Case) -> Measure:
    def measure(late_us: int, pass_us: int) -> tuple[Report, Loop]:
        report, _, loop = judge(case, wall=True, late_us=late_us, pass_us=pass_us)
        return report, loop

    return measure


def wired(blocked: str, contexts: tuple[ssl.SSLContext, ssl.SSLContext]) -> Measure:
    case = Case((("model", "wire"),), blocked)

    def measure(late_us: int, pass_us: int) -> tuple[Report, Loop]:
        report, _, loop = judge_wire(case, contexts=contexts, late_us=late_us, pass_us=pass_us)
        return report, loop

    return measure


def tls(run: Path) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    prepare_loopback_tls(run)
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(run / "loopback.crt")
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(run / "loopback.crt", run / "loopback.key")
    return client, server


def last(times: list[int | None]) -> int | None:
    """The last of the applicable classes, unavailable if one of them is."""
    seen = [us for us in times if us is not None]
    return max(seen) if seen and len(seen) == len(times) else None


def summary(times: list[int | None]) -> str:
    """The statistics of contracts/metrics: the mean of the middle pair, nearest ranks and
    no substitute for a missing observation."""
    valid = sorted(us for us in times if us is not None)
    count = f"valid={len(valid)}/{len(times)} missing={len(times) - len(valid)}"
    if not valid:
        return f"{count} p50=null p95=null p99=null max=null"
    tails = [valid[ceil(len(valid) * p / 100) - 1] for p in (95, 99)]
    return f"{count} p50={median(valid):.10g} p95={tails[0]} p99={tails[1]} max={valid[-1]}"


def values(report: Report) -> dict[str, int | None]:
    return {
        "fence": report.fenced_us,
        "join": report.joined_us,
        "dispatch": last([stop.dispatched_us for stop in report.stops]),
        "exit": last([stop.exited_us for stop in report.stops]),
        "socket": report.released_us,
        "teardown": report.teardown_us,
        "quiet": report.quiet_us,
    }


def collect(measure: Measure, load: tuple[int, int], runs: int) -> tuple[list[Report], Loop, int]:
    reports: list[Report] = []
    outside, worst = 0, None
    while len(reports) < runs:
        report, loop = measure(*load)
        if not loop.inside:
            outside += 1
            if outside > 3 * runs:
                raise SystemExit("this machine is too busy to stay inside the envelope")
            continue
        reports.append(report)
        if worst is None or loop.max_late > worst.max_late:
            worst = loop
    assert worst is not None
    return reports, worst, outside


def show(name: str, load: str, reports: list[Report], worst: Loop, outside: int) -> int:
    failed = [report.failures for report in reports if report.failures]
    print(
        f"{name:9} {load:5} n={len(reports)} failed={len(failed)} outside={outside} "
        f"late={worst.max_late} pass={worst.max_pass}"
    )
    rows = [values(report) for report in reports]
    for step in rows[0]:
        print(f"    {step:8} {summary([row[step] for row in rows])}")
    for failures in failed[:3]:
        print("   ", *failures, sep=" | ")
    return len(failed)


def main(runs: int) -> int:
    with TemporaryDirectory() as directory:
        contexts = tls(Path(directory))
        good = {
            "hooks": plain(CONTAINED),
            "ack": plain(replace(CONTAINED, blocked="ack")),
            "drain": plain(replace(CONTAINED, blocked="drain")),
            "tls": wired("", contexts),
            "tls-ack": wired("ack", contexts),
            "tls-ctl": wired("control", contexts),
            "in-loop": plain(Case((("asr", "final"),))),
            "child": plain(Case((("asr", "native"),))),
            "own-asr": plain(Case((("asr", "final"),), trigger="provider")),
            "own-tts": plain(Case((("tts", "body"),), trigger="provider")),
        }
        bad = 0
        for load, injected in LOADS.items():
            for name, measure in good.items():
                bad += show(name, load, *collect(measure, injected, runs if load == "worst" else 5))
        for provider, stage in ALL.stages:
            # The gateway's own limit takes 10 s. Its faults run on virtual time.
            for trigger in ("peer",) if provider == "model" else ("peer", "provider"):
                for fault in Fault:
                    stall = ((provider, stage),)
                    case = Case(stall, trigger=trigger, faulty=provider, fault=fault)
                    report, _ = plain(case)(*LOADS["worst"])
                    missed = not report.failures and not cuts_itself(case)
                    bad += missed
                    verdict = " | ".join(report.failures) or ("MISSED" if missed else "cut itself")
                    print(f"{provider:5} {trigger:8} {fault.name:12}", verdict)
    print("unexpected results:", bad)
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 20))
