"""ENV-6 and SES-4 for device reports, and their join with the server's own trace."""

import json
from pathlib import Path
from typing import Any

import pytest

from mikrobi.sessions.resume import telemetry
from mikrobi.sessions.resume.telemetry import Media, Telemetry
from tests.sv_006.test_session import waiting
from tests.sv_022.rig import Rig, hello
from tools.compare.join import REGISTRY, ROOT, join
from tools.metrics.contract import load_object, validate_record

FROZEN = json.loads(Path("contracts/v1/telemetry.json").read_bytes())
FIRST = Media(1, 0, 0, 320)


def test_tables_equal_the_frozen_registry() -> None:
    def ranges(section: str) -> dict[str, tuple[int, int]]:
        return {
            name: tuple(FROZEN["types"][kind])
            for kind, names in FROZEN[section].items()
            for name in names
        }

    assert telemetry.BOOT | telemetry.GAUGES == ranges("counters")
    assert ranges("marks") == telemetry.MARKS
    assert FROZEN["codes"] == {
        "reconnect_cause": list(telemetry.RECONNECT_CAUSES),
        "fault_phase": list(telemetry.FAULT_PHASES),
    }
    assert FROZEN["metrics"] == telemetry.REVISION


def test_every_key_takes_exactly_its_range() -> None:
    reports = Telemetry(1)
    counters = telemetry.BOOT | telemetry.GAUGES | telemetry.CODES
    for allowed, send in (
        (counters, lambda values: reports.health(0, values)),
        (telemetry.MARKS, lambda values: reports.timing(1, 1, values, None)),
    ):
        for name, (least, most) in allowed.items():
            assert send({name: least}) and send({name: most})
            wrong: tuple[object, ...] = (
                least - 1,
                most + 1,
                float(least),
                str(least),
                None,
                True,
                [least],
                {},
            )
            for bad in wrong:
                with pytest.raises(ValueError, match="^invalid telemetry$"):
                    send({name: bad})
        shapes: tuple[Any, ...] = ({"serial_number": 1}, {"device": {}}, [], None, "x")
        for shape in shapes:
            with pytest.raises(ValueError, match="^invalid telemetry$"):
                send(shape)


def test_a_health_report_splits_by_destination() -> None:
    report = Telemetry(4).health(
        9, {"device_hello_complete": 5, "drops": 2, "reconnect_cause": 7, "fault_phase": 13}
    )
    assert report.record == {
        "revision": "metrics-v1.0",
        "session": 4,
        "markers": {"device": {"device_hello_complete": 5}},
        "counters": {"drops": 2},
    }
    assert report.codes == {"reconnect_cause": 7, "fault_phase": 13}
    whole = load_object(ROOT / "examples/wake.json")["record"] | report.record
    validate_record(REGISTRY, whole)


def test_uptime_never_decreases() -> None:
    reports = Telemetry(1)
    assert reports.health(5, {}) and reports.health(5, {})
    for bad in (4, -1, 2**53, True, 6.0):
        with pytest.raises(ValueError):
            reports.health(bad, {})
    with pytest.raises(ValueError):
        reports.health(50, {"drops": -1})
    assert reports.health(5, {})  # The refused report did not move the mark.
    assert Telemetry(2).health(0, {}) and reports.health(2**53 - 1, {})


@pytest.mark.parametrize("turn", [0, 3, 2**32, True, None, "1"])
def test_timing_names_a_retired_turn(turn: object) -> None:
    reports = Telemetry(1)
    assert reports.timing(1, 2, {}, None) and reports.timing(2, 2, {}, None)
    with pytest.raises(ValueError):
        reports.timing(turn, 2, {}, None)


@pytest.mark.parametrize(
    "position", [(0, 0, 0, 1), (1, -1, 0, 1), (1, 0, -1, 1), (1, 0, 0, 0), (1, 0, 2**32 - 1, 1)]
)
def test_media_position_is_bounded(position: tuple[int, int, int, int]) -> None:
    with pytest.raises(ValueError):
        Media(*position)
    assert Media(2, 0, 2**32 - 2, 1).fields()["samples"] == {
        "domain": "playout",
        "start": 2**32 - 2,
        "count": 1,
        "rate_hz": 24_000,
    }


def attempt(number: int) -> dict[str, Any]:
    """What the harness knows about an attempt, without any correlation of its own."""
    record: dict[str, Any] = load_object(ROOT / "examples/wake.json")["record"]
    for name in ("session", "turn", "stream", "sequence", "samples", "markers", "counters"):
        del record[name]
    return record | {"attempt": number, "ordinal": number}


@pytest.mark.asyncio
async def test_records_of_both_ends_join_across_a_reconnect() -> None:
    """Turn 1 exists in both sessions, so only the session number tells them apart."""
    rig = Rig()
    devices, servers = [], []
    async with rig.session() as old:
        await old.turn(1)
        fields = old.owner.timing(1, 1, {"device_first_uplink_write": 40}, FIRST)
        assert fields
        devices.append(attempt(1) | fields)
        servers.append(attempt(1) | old.owner.server_record(1, old.session.trace, FIRST))
        with pytest.raises(ValueError):
            old.owner.timing(2, 1, {}, FIRST)
        async with rig.session(hello("s1", 1)) as new:
            assert old.owner.timing(1, 1, {}, FIRST) is None
            fence = new.session.start(1, waiting, "cancel")
            assert new.session.peer_cancel(fence, "ack")
            await rig.clock.advance(1)
            fields = new.owner.timing(1, 1, {"device_abort_received": 7}, FIRST)
            assert fields
            devices.append(attempt(2) | fields)
            servers.append(attempt(2) | new.owner.server_record(1, new.session.trace, FIRST))
    joined = join(devices, servers[::-1], [])
    assert joined.counts["server"]["paired"] == 2
    assert joined.turns[1]["markers"]["device"] == {"device_abort_received": 7}
    assert joined.turns[1]["markers"]["server"]["server_abort_turn_fenced"] == 1
    crossed = [servers[0] | {"attempt": 2}, servers[1] | {"attempt": 1}]
    assert join(devices, crossed, []).counts["server"]["mismatched"] == 2
    exported = json.dumps([devices, servers])
    for private in ("s1", "s2", "robot-a", "device-a", "home-a", "heard", "spoken", "sid"):
        assert f'"{private}' not in exported
