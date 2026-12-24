"""Synthetic households. Their robots are throwaway sims, unless the caller says otherwise.

root/                 0700, made fresh and deleted by whoever made it
  ca.crt  server.key  0600 key, one-day certificate for 127.0.0.1 and localhost
  h1d1  h1d2  h2d1    0600, the bearer secret of robot d1 of household h1, and so on
"""

from dataclasses import dataclass
from os import O_CREAT, O_EXCL, O_WRONLY, fdopen
from os import open as open_descriptor
from pathlib import Path
from secrets import token_urlsafe

from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Device, Directory, Household
from mikrobi.identity.principals import Board, Redacted
from mikrobi.identity.quotas import Quota

FEATURES = frozenset({"silence", "tools", "expressions", "resume"})
DAY_MS = 86_400_000
MAX_ROBOTS = 16
# Connections and provider work share this account. The doubles use none of it.
UNITS = Quota(1_000_000)
ZONE = "Europe/Budapest"


@dataclass(frozen=True, slots=True, repr=False)
class Robot(Redacted):
    household: str
    device: str
    secret: str
    board: Board

    @property
    def name(self) -> str:
        return self.household + self.device

    @property
    def principal(self) -> str:
        return f"{self.name}-{self.board}"


class House:
    """`households` with `devices` robots each. A new secret for each robot of each House.

    A given `secret` is for a House with one robot. Two robots never share one.
    No robot is admitted any more `days` after the start.
    """

    def __init__(
        self,
        households: int = 2,
        devices: int = 1,
        *,
        board: Board = Board.SIM,
        secret: str | None = None,
        days: int = 1,
    ) -> None:
        if households < 1 or devices < 1 or households * devices > MAX_ROBOTS:
            raise ValueError(f"1 to {MAX_ROBOTS} robots")
        if secret is not None and households * devices != 1:
            raise ValueError("a secret belongs to one robot")
        self._valid_ms = days * DAY_MS
        self.robots = tuple(
            Robot(f"h{home}", f"d{device}", token_urlsafe(32) if secret is None else secret, board)
            for home in range(1, households + 1)
            for device in range(1, devices + 1)
        )

    def enroll(self, directory: Directory, now_ms: int) -> None:
        for household in sorted({robot.household for robot in self.robots}):
            directory.put_household(Household(household, FEATURES, UNITS))
        for robot in self.robots:
            directory.put_device(
                Device(robot.name, robot.household, robot.principal, robot.board, UNITS)
            )
            # From an hour ago, so that a robot with a slower clock is not in its future.
            valid = Credential(
                Digest.of(robot.secret), 1, now_ms - 3_600_000, now_ms + self._valid_ms
            )
            directory.enroll(robot.principal, robot.board, valid)

    def write(self, root: Path) -> None:
        """Pre: `root` is private and has none of these files."""
        for robot in self.robots:
            descriptor = open_descriptor(root / robot.name, O_WRONLY | O_CREAT | O_EXCL, 0o600)
            with fdopen(descriptor, "w") as file:
                file.write(robot.secret)
