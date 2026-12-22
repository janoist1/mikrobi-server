"""Timings of the listener on this machine. By hand: python -m tests.integration.v1.measure

One process holds the server and the robots, on real time and real loopback TLS, so the
figures include the work of the robots. They are evidence, never a gate.
"""

import asyncio
import ssl
from collections.abc import Awaitable, Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

from addon.v1.__main__ import certify, server_tls
from addon.v1.house import House
from addon.v1.listener import Listener, listening
from addon.v1.providers import SETS
from tests.integration.v1.robot import Robot

STARTS, TURNS, ROBOTS = 40, 10, 4


def tail(values: list[float], unit: str) -> str:
    ordered = sorted(values)

    def at(share: float) -> float:
        return ordered[min(len(ordered) - 1, int(share * len(ordered)))]

    return f"n={len(ordered)} p50={at(0.5):.2f} p95={at(0.95):.2f} max={ordered[-1]:.2f} {unit}"


async def until(done: Callable[[], bool]) -> None:
    end = perf_counter() + 20
    for _ in iter(done, True):
        assert perf_counter() < end
        await asyncio.sleep(0.001)


async def at_rate(step: Callable[[int], Any], count: int) -> None:
    """Every 20 ms, without drift."""
    start = asyncio.get_running_loop().time()
    for number in range(count):
        step(number)
        await asyncio.sleep(max(0, start + 0.02 * (number + 1) - asyncio.get_running_loop().time()))


async def connect(robot: Robot) -> tuple[float, float]:
    """TCP, TLS and the 101, then hello up to its acknowledgement, in ms."""
    start = perf_counter()
    assert await robot.dial() == 101
    upgraded = perf_counter()
    robot.hello()
    await until(lambda: robot.device.state == "open")
    return (upgraded - start) * 1e3, (perf_counter() - upgraded) * 1e3


async def play(robot: Robot) -> None:
    await at_rate(lambda number: robot.render(report=number % 10 == 0), 1_000_000)


async def talk(robot: Robot, listener: Listener, found: dict[str, list[float]]) -> None:
    arrivals: list[float] = []
    robot.on_message = lambda m: arrivals.append(perf_counter()) if m["type"] == "media" else None
    connection = next(c for c in listener.connections if c.session and c._sid == robot.sid)
    for _ in range(TURNS):
        arrivals.clear()
        robot.log.clear()
        robot.listen("manual")
        await at_rate(lambda _: robot.speak(voiced=True), 30)
        robot.stop()
        stopped = perf_counter()
        await until(lambda: robot.flow[-1:] == ["turn_end"])
        assert connection.session is not None
        assert robot.last("turn_end")["outcome"] == "ok"
        counts = connection.session.trace.counters
        found["first packet after the button, ms"].append((arrivals[0] - stopped) * 1e3)
        found["packets/s of a reply"].append((len(arrivals) - 1) / (arrivals[-1] - arrivals[0]))
        found["server queue age, ms"].append((counts.get("server_queue_age_us") or 0) / 1e3)
        found["server queue depth"].append(counts.get("queue_high_water") or 0)
        found["drops"].append(counts.get("drops") or 0)
    found["inbox depth"].append(connection.link.peak)
    found["inbox bytes"].append(connection.link.peak_bytes)


async def measure(root: Path) -> None:
    certify(root)
    tls = ssl.create_default_context(cafile=str(root / "ca.crt"))
    house = House(ROBOTS)
    names = ["first packet after the button, ms", "packets/s of a reply", "server queue age, ms"]
    names += ["server queue depth", "drops", "inbox depth", "inbox bytes"]
    async with listening(house, server_tls(root), SETS["doubles"]) as listener:
        robots = [Robot(listener.authority, one.secret, tls) for one in house.robots]
        times: list[tuple[float, float]] = []
        for _ in range(STARTS):
            times.append(await connect(robots[0]))
            robots[0].cut()
            await until(lambda: not listener.connections)
        print("TCP + TLS + 101, ms:", tail([one for one, _ in times], ""))
        print("hello to hello_ack, ms:", tail([two for _, two in times], ""))
        for robot in robots:
            await connect(robot)
        for speakers in (robots[:1], robots):
            found: dict[str, list[float]] = {name: [] for name in names}
            players = [asyncio.create_task(play(robot)) for robot in speakers]
            jobs: list[Awaitable[None]] = [talk(robot, listener, found) for robot in speakers]
            await asyncio.gather(*jobs)
            for player in players:
                player.cancel()
            print(f"-- {len(speakers)} robots at once, {TURNS} turns each")
            for name, values in found.items():
                print(f"{name}:", tail(values, ""))
        for robot in robots:
            robot.cut()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="mikrobi-measure-") as private:
        asyncio.run(measure(Path(private)))
