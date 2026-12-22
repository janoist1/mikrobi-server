"""R1–R4. No I/O. Events represent completed local checks or explicit faults."""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256

from tools.schema.validator import Object


def compatible(manifest: Object) -> bool:
    """Synthetic local reader set. The manifest shape is checked before use."""
    local = dict(
        board="t25s",
        layout="dual",
        bootloader="rollback",
        image_format="esp-app",
        app="app2",
        pack="pack1",
        store="store1",
    )
    return all(manifest[key] == value for key, value in local.items())


def verified(manifest: Object, image: bytes) -> bool:
    return (
        compatible(manifest)
        and len(image) == manifest["size"]
        and sha256(image).hexdigest() == manifest["sha256"]
    )


@dataclass(frozen=True)
class Slot:
    """Valid bytes passed verification. Confirmed records the bootloader validity mark."""

    content: bytes = b""
    valid: bool = False
    confirmed: bool = False


@dataclass(frozen=True)
class Release:
    """Only the inactive slot is writable. Selection and trial boot are separate commits."""

    phase: str = "idle"
    slots: tuple[Slot, Slot] = (Slot(b"old", True, True), Slot())
    running: int = 0
    selected: int = 0
    marker: int = 1
    last: int = -1
    outcome: str | None = None
    manifest: Object | None = None
    highest: int = -1
    attempts: int = 0

    def write(self, index: int, slot: Slot) -> Release:
        slots = (slot, self.slots[1]) if index == 0 else (self.slots[0], slot)
        return replace(self, slots=slots)

    def conclude(self, outcome: str) -> Release:
        assert self.manifest
        return replace(
            self, phase="idle", manifest=None, last=self.manifest["selection"], outcome=outcome
        )

    def offer(self, manifest: Object) -> Release:
        selection = manifest["selection"]
        if selection <= self.last or selection < self.highest:
            return self
        observed = (
            replace(self, highest=selection, attempts=0) if selection > self.highest else self
        )
        if not compatible(manifest):
            return observed
        offered = replace(observed, phase="offered", manifest=manifest)
        current = self.slots[self.running]
        if current.confirmed and sha256(current.content).hexdigest() == manifest["sha256"]:
            return offered.conclude("confirmed")
        return offered

    def transfer(self, event: str, image: bytes) -> Release:
        assert self.manifest
        if event == "finish" and verified(self.manifest, image):
            staged = self.write(1 - self.running, Slot(image, True))
            return replace(staged, phase="verified")
        retry = replace(self, phase="offered", attempts=self.attempts + 1)
        return retry.conclude("failed") if retry.attempts == 3 else retry

    def health(self, local_ok: bool, elapsed_ms: int) -> Release:
        if self.phase != "pending-boot":
            return self
        if self.slots[self.running].confirmed:
            return self.conclude("confirmed")
        if local_ok and elapsed_ms <= 30000:
            return self.step("mark-valid").conclude("confirmed")
        return self.rollback()

    def rollback(self) -> Release:
        """The candidate may have failed before it ever reached pending-boot."""
        previous = 1 - self.selected
        invalid = self.write(self.selected, replace(self.slots[self.selected], valid=False))
        return replace(invalid, running=previous, selected=previous).conclude("rolled-back")

    def step(self, event: str, manifest: Object | None = None, image: bytes = b"") -> Release:
        match self.phase, event:
            case "idle", "offer" if manifest:
                return self.offer(manifest)
            case (("offered" | "downloading" | "verified"), ("withdraw" | "replace")):
                return replace(self, phase="idle", manifest=None)
            case "offered", "download":
                return replace(self.write(1 - self.running, Slot()), phase="downloading")
            case "downloading", ("finish" | "reset" | "timeout" | "stall" | "artifact-error"):
                return self.transfer(event, image)
            case "verified", "select" if self.slots[1 - self.running].valid:
                return replace(self, phase="selected", selected=1 - self.running)
            case "selected", "boot-candidate":
                return replace(self, phase="pending-boot", running=self.selected)
            case (("selected" | "pending-boot"), "boot-previous"):
                return self.rollback()
            case "pending-boot", "mark-valid":
                return self.write(self.running, replace(self.slots[self.running], confirmed=True))
            case "pending-boot", "boot-candidate" if self.slots[self.running].confirmed:
                return self.conclude("confirmed")
            case "pending-boot", ("healthy" | "reset" | "fail" | "timeout"):
                return self.health(event == "healthy", 30000)
            case _:
                return self
