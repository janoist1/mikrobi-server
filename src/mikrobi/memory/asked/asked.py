"""The solutions that a household had. The package contract states the rules."""

from collections.abc import Callable

from mikrobi.storage.store import Place, Rows, Store

KEEP = 300
EVERY = "*"  # The device of what belongs to all of them.


class Asked:
    def __init__(self, save: Callable[[str, str], None] = lambda kind, solution: None) -> None:
        self._save = save
        self._store: tuple[Store, Place] | None = None
        self._kinds: dict[str, dict[str, str]] = {}
        """By the lowercase solution, the oldest first."""

    def latest(self, kind: str) -> tuple[str, ...]:
        return tuple(reversed(self._kinds.get(kind, {}).values()))

    def add(self, kind: str, solution: str) -> None:
        self._put(kind, solution)
        self._save(kind, solution.lower())

    async def delete_all(self) -> None:
        """What was added before is gone from the disk when it returns."""
        self._kinds.clear()
        if self._store is not None:
            store, place = self._store
            await store.run(place, lambda rows: rows.delete("asked"))

    def _put(self, kind: str, solution: str) -> None:
        known = self._kinds.setdefault(kind, {})
        known.pop(solution.lower(), None)
        known[solution.lower()] = solution
        if len(known) > KEEP:
            del known[next(iter(known))]


async def recorded(store: Store, household: str) -> Asked:
    place = Place(household, EVERY)

    def save(kind: str, solution: str) -> None:
        def work(rows: Rows) -> None:
            rows.delete("asked", "kind = ? AND solution = ?", kind, solution)
            rows.insert("asked", kind=kind, solution=solution)
            for (n,) in rows.select(
                "asked", "n", "kind = ?", kind, tail=f"ORDER BY n DESC LIMIT 1 OFFSET {KEEP}"
            ):
                rows.delete("asked", "kind = ? AND n <= ?", kind, n)

        store.post(place, work)

    asked = Asked(save)
    asked._store = store, place
    for kind, solution in await store.run(
        place, lambda rows: rows.select("asked", "kind, solution", tail="ORDER BY n")
    ):
        asked._put(str(kind), str(solution))
    return asked
