"""Whether a request is one of some commands and nothing else. The package tells the source."""

from collections.abc import Iterable

from mikrobi.language import pack
from mikrobi.language.text import Words


def _after(spoken: Words, start: int, phrases: Iterable[Words]) -> list[int]:
    """Every position that a run of phrases from `start` can reach."""
    reached = [start]
    for at in reached:
        ends = {at + len(phrase) for phrase in phrases if spoken[at : at + len(phrase)] == phrase}
        reached += sorted(ends.difference(reached))
    return reached


def is_request(spoken: Words, commands: Iterable[Words]) -> bool:
    """One or more commands, with nothing around them but politeness."""
    more = pack.words.POLITE.union(commands)
    return any(
        spoken[start : start + len(command)] == command
        and len(spoken) in _after(spoken, start + len(command), more)
        for start in _after(spoken, 0, pack.words.LEADS)
        for command in commands
    )
