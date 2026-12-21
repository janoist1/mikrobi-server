"""Deliberate bugs in the critical checks, and the comparison that has to notice each of them."""

import sys
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import pytest

from tests.sv_005.model import MODULES

SOURCE = Path(__file__).resolve().parents[2] / "src/mikrobi/identity"


class Mutant(NamedTuple):
    name: str
    module: str
    old: str
    new: str
    topic: str
    also: tuple[str, str] | None = None  # A second change, if one alone is no plausible bug.


CREDENTIAL_MUTANTS = [
    Mutant(
        "revoked_stays_active",
        "directory",
        "        self._retire(enrollment, lambda c: c.generation <= boundary)\n",
        "",
        "connect",
    ),
    Mutant(
        "revocation_stops_short", "directory", "generation <= bou", "generation < bou", "connect"
    ),
    Mutant("end_is_inclusive", "directory", "now >= c.until_ms", "now > c.until_ms", "connect"),
    Mutant("early_is_admitted", "directory", " or now < found[1].from_ms", "", "authenticated"),
    Mutant(
        "rollback_revives",
        "directory",
        "found = enrollment, credential\n        if found is None",
        "found = enrollment, credential\n        if found and now >= found[1].until_ms:\n"
        "            return None\n        if found is None",
        "connect",
        ("now = self._retire_ended()", "now = self.clocks.utc_ms()"),
    ),
    Mutant(
        "overlap_never_ends",
        "directory",
        "min(c.until_ms, overlap_until_ms)",
        "c.until_ms",
        "connect",
    ),
    Mutant(
        "overlap_extends",
        "directory",
        "min(c.until_ms, overlap_until_ms)",
        "overlap_until_ms",
        "authenticated",
    ),
    Mutant(
        "claim_is_trusted",
        "admission",
        '(_single(headers, "authorization") or "")',
        '(_single(headers, "x-principal") and "Bearer sim-c.1"'
        ' or _single(headers, "authorization") or "")',
        "connect",
    ),
]

BINDING_MUTANTS = [
    Mutant("wrong_board", "directory", " or devices[0].board != enrollment.board", "", "connect"),
    Mutant("ambiguous_device", "directory", "len(devices) != 1", "not devices", "connect"),
    Mutant("disabled_device", "directory", " and device.enabled", "", "connect"),
    Mutant("disabled_household", "directory", " and household.enabled", "", "kept identity"),
    Mutant(
        "revocation_keeps_scopes",
        "directory",
        "boundary)\n        enrollment.epoch += 1",
        "boundary)",
        "current",
    ),
    Mutant(
        "rebinding_keeps_epoch",
        "directory",
        "= bound\n                enrollment.epoch += 1",
        "= bound",
        "current",
    ),
    Mutant(
        "epoch_not_compared",
        "directory",
        "enrollment.scope() == scope",
        "enrollment.bound == (scope.device, scope.household)",
        "foreign scope",
    ),
    Mutant(
        "kept_identity_resolves",
        "directory",
        "scope is None or not self.holds(scope)",
        "scope is None",
        "kept identity",
    ),
    Mutant(
        "budgets_for_any_scope",
        "directory",
        "            return None\n        return self._budgets",
        "            pass\n        return self._budgets",
        "foreign scope",
    ),
    Mutant(
        "household_not_compared",
        "directory",
        "        if not self.holds(scope):\n            return None\n        return self._budgets",
        "        real = self._enrollments[scope.principal].scope()\n"
        "        if real is None or (real.device, real.epoch) != (scope.device, scope.epoch):\n"
        "            return None\n        return self._budgets",
        "foreign scope",
    ),
    Mutant(
        "foreign_policy",
        "directory",
        "self._households[scope.household].features",
        "frozenset().union(*(h.features for h in self._households.values()))",
        "policy",
    ),
]

ROUTE_MUTANTS = [
    Mutant("host_ignored", "admission", '_single(headers, "host") != authority or ', "", "connect"),
    Mutant("method_ignored", "admission", "(method, path) != route", "path != route[1]", "connect"),
    Mutant(
        "query_ignored", "admission", "Denial(Reason.QUERY) if query else None", "None", "connect"
    ),
    Mutant("upgrade_ignored", "admission", "not upgrades or ", "", "connect"),
    Mutant("any_profile", "admission", "identity.board not in listener.boards", "False", "connect"),
]

SESSION_MUTANTS = [
    Mutant("older_stays", "admission", "if older is not None:", "if False:", "budget"),
    Mutant(
        "denial_fences_older",
        "admission",
        "        charge = self._ledger.reserve(1, *budgets)\n",
        "        if older is not None:\n"
        "            self.release(older)\n"
        "        charge = self._ledger.reserve(1, *budgets)\n",
        "connect",
    ),
    Mutant(
        "capacity_keeps_charge",
        "admission",
        "            self._ledger.release(charge)\n",
        "",
        "budget",
    ),
    Mutant(
        "fenced_is_upgraded",
        "admission",
        "if not self.is_current(admission) or self._live",
        "if admission not in self._live or self._live",
        "commit",
    ),
    Mutant(
        "fenced_reserves",
        "admission",
        "if not self.is_current(admission) or not self._live",
        "if admission not in self._live or not self._live",
        "use",
    ),
    Mutant(
        "usage_before_upgrade",
        "admission",
        " or not self._live[admission].upgraded",
        "",
        "use",
    ),
]

DEMO_MUTANTS = [
    Mutant("grant_is_reusable", "admission", " if stored not in spent]", "]", "visit"),
    Mutant(
        "grant_never_expires",
        "admission",
        "any(now < stored.until_ms for stored in spent)",
        "bool(spent)",
        "visit",
    ),
    Mutant(
        "grant_lost_to_foreign_origin",
        "admission",
        "            return Denial(Reason.ORIGIN)\n        if not self._spend",
        "            self._spend_grant(listener, _demo_grant(headers))\n"
        "            return Denial(Reason.ORIGIN)\n        if not self._spend",
        "visit",
    ),
    Mutant(
        "demo_takes_robot_slots",
        "admission",
        "self._demo_slots, None",
        "self._device_slots, None",
        "budget",
    ),
    Mutant(
        "grant_crosses_listeners",
        "admission",
        "in matching if stored.listener == listener]",
        "in matching]",
        "visit",
    ),
    Mutant(
        "foreign_listener_spends",
        "admission",
        " if stored not in spent]",
        " if stored not in matching]",
        "grant",
    ),
    Mutant(
        "durations_use_utc",
        "admission",
        "directory.clocks.monotonic_ms",
        "directory.clocks.utc_ms",
        "visit",
    ),
    Mutant(
        "grants_are_unbounded",
        "admission",
        "len(self._grants) >= self._limits.demo_grants",
        "False",
        "grant",
    ),
    Mutant(
        "grant_for_foreign_origin",
        "admission",
        "            return Denial(Reason.ORIGIN)\n        if challenge",
        "            pass\n        if challenge",
        "grant",
    ),
]

QUOTA_MUTANTS = [
    Mutant(
        "first_window_drops_usage",
        "quotas",
        "if old is None or self._window_end is not None:",
        "if old is not None and self._window_end is not None:",
        "budget",
    ),
    Mutant(
        "shorter_window_ends_sooner",
        "quotas",
        "max(self._window_end or 0, now_ms + quota.window_ms)",
        "now_ms + quota.window_ms",
        "budget",
    ),
    Mutant(
        "longer_window_ends_sooner",
        "quotas",
        "max(self._window_end or 0, now_ms + quota.window_ms)",
        "(self._window_end or now_ms + quota.window_ms)",
        "budget",
    ),
    Mutant("same_window_extends", "quotas", " or old == quota.window_ms:", ":", "budget"),
    Mutant(
        "removed_window_loses_its_end",
        "quotas",
        "        if quota.window_ms is None or old",
        "        if quota.window_ms is None:\n            self._window_end = None\n"
        "        if quota.window_ms is None or old",
        "budget",
    ),
    Mutant(
        "refusal_starts_a_window",
        "quotas",
        "        if not all(budget.affords",
        "        for budget in budgets:\n            budget.renew(now)\n"
        "        if not all(budget.affords",
        "budget",
    ),
    Mutant(
        "ended_window_is_extended",
        "quotas",
        "            self.used, self._window_end = 0, None\n",
        "            pass\n",
        "budget",
    ),
    Mutant(
        "household_unlimited",
        "quotas",
        "for budget in budgets):\n            return None",
        "for budget in budgets[:1]):\n            return None",
        "connect",
    ),
    Mutant("one_too_many", "quotas", "return units <= self", "return units - 1 <= self", "connect"),
    Mutant(
        "reset_forgets_reserved",
        "quotas",
        "            self.used = 0\n",
        "            self.used = self.reserved = 0\n",
        "budget",
    ),
    Mutant("window_ends_late", "quotas", "or now_ms >= self._w", "or now_ms > self._w", "budget"),
    Mutant(
        "window_ends_early", "quotas", "or now_ms >= self._w", "or now_ms > 0 * self._w", "budget"
    ),
    Mutant("settled_twice", "quotas", "        del self._open[reservation]\n", "", "budget"),
    Mutant("usage_not_charged", "quotas", "budget.used += used", "pass", "budget"),
]

MUTANTS = [
    *CREDENTIAL_MUTANTS,
    *BINDING_MUTANTS,
    *ROUTE_MUTANTS,
    *SESSION_MUTANTS,
    *DEMO_MUTANTS,
    *QUOTA_MUTANTS,
]


def rebuild(patch: pytest.MonkeyPatch, mutant: Mutant | None) -> None:
    """Load the package again, with one change. The file name keeps it out of the coverage data."""
    for name in MODULES:
        source = (SOURCE / f"{name}.py").read_text()
        if mutant and mutant.module == name:
            for old, new in ((mutant.old, mutant.new), mutant.also or ("", "")):
                assert not old or source.count(old) == 1, "the mutant no longer applies"
                source = source.replace(old, new) if old else source
        loaded = ModuleType(f"mikrobi.identity.{name}")
        patch.setitem(sys.modules, loaded.__name__, loaded)
        exec(compile(source, f"<rebuilt {name}>", "exec"), loaded.__dict__)
