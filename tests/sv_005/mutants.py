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


CREDENTIAL_MUTANTS = [
    Mutant("revoked_is_admitted", "directory", "valid and not revoked", "valid", "connect"),
    Mutant("expiry_is_inclusive", "directory", "now_ms < cred", "now_ms <= cred", "connect"),
    Mutant("early_is_admitted", "directory", "credential.from_ms <= ", "0 <= ", "connect"),
    Mutant(
        "boundary_moves_back",
        "directory",
        "max(enrollment.revoked_through, boundary)",
        "boundary",
        "connect",
    ),
    Mutant(
        "overlap_never_ends",
        "directory",
        "min(c.until_ms, overlap_until_ms)",
        "c.until_ms",
        "connect",
    ),
    Mutant(
        "overlap_revives",
        "directory",
        "min(c.until_ms, overlap_until_ms)",
        "overlap_until_ms",
        "connect",
    ),
    Mutant(
        "claim_is_trusted",
        "admission",
        "enrollment = self._directory.authenticate(",
        "claimed = self._directory._enrollments.get(_single(headers, 'x-principal') or '')\n"
        "        enrollment = claimed or self._directory.authenticate(",
        "connect",
    ),
]

BINDING_MUTANTS = [
    Mutant("wrong_board", "directory", " or devices[0].board != enrollment.board", "", "connect"),
    Mutant("ambiguous_device", "directory", "len(devices) != 1", "not devices", "current"),
    Mutant("disabled_device", "directory", " and device.enabled", "", "connect"),
    Mutant("disabled_household", "directory", " and household.enabled", "", "current"),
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
        "current",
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
    Mutant(
        "any_profile", "admission", "enrollment.board not in listener.boards", "False", "connect"
    ),
]

SESSION_MUTANTS = [
    Mutant("older_stays", "admission", "if older is not None:", "if False:", "connect"),
    Mutant(
        "denial_fences_older",
        "admission",
        "        charge = self._ledger.reserve(1, *budgets)\n",
        "        if older is not None:\n"
        "            self.release(older)\n"
        "        charge = self._ledger.reserve(1, *budgets)\n",
        "budget",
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
    Mutant("grant_is_reusable", "admission", " if stored not in matching]", "]", "visit"),
    Mutant(
        "grant_never_expires",
        "admission",
        "any(now < until for _, until in matching)",
        "bool(matching)",
        "visit",
    ),
    Mutant(
        "grant_lost_to_foreign_origin",
        "admission",
        "            return Denial(Reason.ORIGIN)\n        if not self._spend",
        "            self._spend_grant(_demo_grant(headers))\n"
        "            return Denial(Reason.ORIGIN)\n        if not self._spend",
        "visit",
    ),
    Mutant(
        "demo_takes_robot_slots",
        "admission",
        "self.demo_slots, None",
        "self.device_slots, None",
        "budget",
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
        "household_unlimited",
        "quotas",
        "for budget in budgets):\n            return None",
        "for budget in budgets[:1]):\n            return None",
        "connect",
    ),
    Mutant("one_too_many", "quotas", "any(units > ", "any(units - 1 > ", "connect"),
    Mutant(
        "reset_forgets_reserved",
        "quotas",
        "            self.used = 0\n",
        "            self.used = self.reserved = 0\n",
        "budget",
    ),
    Mutant("window_ends_late", "quotas", "now_ms >= self._w", "now_ms > self._w", "budget"),
    Mutant("window_ends_early", "quotas", "now_ms >= self._w", "now_ms > 0 * self._w", "budget"),
    Mutant("settled_twice", "quotas", "        del self._open[reservation]\n", "", "settle"),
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
            assert source.count(mutant.old) == 1, "the mutant no longer applies"
            source = source.replace(mutant.old, mutant.new)
        loaded = ModuleType(f"mikrobi.identity.{name}")
        patch.setitem(sys.modules, loaded.__name__, loaded)
        exec(compile(source, f"<rebuilt {name}>", "exec"), loaded.__dict__)
