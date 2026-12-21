"""Runtime settings. They hold no secrets, and a rejected file is never quoted."""

from dataclasses import dataclass
from json import loads

MAX_DRAIN_SECONDS = 30
# After the drain deadline, cancelled work and the health listener get this long to finish.
CLEANUP_SECONDS = 2


class ConfigError(ValueError):
    """The message names the broken rule, never the rejected value or an unknown field."""


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    drain_seconds: float = 5
    health_port: int | None = None  # None opens no listener

    def __post_init__(self) -> None:
        drain, port = self.drain_seconds, self.health_port
        # Exact types, because bool is an int. The comparison also rejects NaN and infinity.
        if type(drain) not in (int, float) or not 0 < drain <= MAX_DRAIN_SECONDS:
            raise ConfigError(f"drain_seconds must be above 0 and at most {MAX_DRAIN_SECONDS}")
        if port is not None and (type(port) is not int or not 1024 <= port <= 65535):
            raise ConfigError("health_port must be null or an integer from 1024 to 65535")

    @property
    def hard_exit_seconds(self) -> float:
        """Upper bound from the first stop signal to process exit."""
        return self.drain_seconds + CLEANUP_SECONDS


def load(path: str) -> RuntimeConfig:
    try:
        with open(path, encoding="utf-8") as source:
            data = loads(source.read())
    except (OSError, ValueError, RecursionError):
        data = None
    # Raise outside the handler. A chained decode error would carry the whole document.
    if not isinstance(data, dict):
        raise ConfigError("config must be a readable JSON object")
    if data.keys() - RuntimeConfig.__annotations__.keys():
        raise ConfigError("config has unknown fields")
    return RuntimeConfig(**data)
