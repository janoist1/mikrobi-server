"""R1–R4. No I/O. Events represent completed local checks or explicit faults."""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256

from tools.schema.validator import Object


@dataclass(frozen=True)
class Release:
    phase: str = "idle"
    fallback_valid: bool = True
    verified: bool = False
    running_candidate: bool = False
    erased: bool = False

    def step(self, event: str) -> Release:
        """Only verified bytes can enter trial boot. No transition writes fallback or NVS."""
        match self.phase, event:
            case "idle", "offer":
                return replace(self, phase="offered")
            case "offered", "download":
                return replace(self, phase="downloading")
            case "downloading", "reset":
                return replace(self, phase="offered")
            case "downloading", "verify":
                return replace(self, phase="verified", verified=True)
            case "verified", "activate" if self.verified and self.fallback_valid:
                return replace(self, phase="pending-boot", running_candidate=True)
            case "pending-boot", "healthy":
                return replace(self, phase="confirmed")
            case "pending-boot", "reset" | "fail" | "timeout":
                return replace(self, phase="rolled-back", running_candidate=False)
            case _:
                return self

    def verify(self, manifest: Object, image: bytes) -> Release:
        return self.step("verify" if verified(manifest, image) else "corrupt")

    def health(self, local_ok: bool, elapsed_ms: int) -> Release:
        if elapsed_ms > 30000:
            return self.step("timeout")
        return self.step("healthy" if local_ok else "fail")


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
