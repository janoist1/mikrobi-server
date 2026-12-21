"""Credential digests with validity intervals. The secret itself is never kept."""

from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest


def require_integers(*values: object) -> None:
    """NaN compares false with everything and would slip through expiry and revocation."""
    if any(type(value) is not int for value in values):
        raise ValueError("generations and times are integers")


class Digest:
    """SHA-256 of a high-entropy secret, comparable only in constant time.

    It has no equality, never shows its value as text and refuses serialization.
    """

    __slots__ = ("_value",)

    def __init__(self, value: bytes) -> None:
        if type(value) is not bytes or len(value) != 32:
            raise ValueError("a digest has 32 bytes")
        self._value = value

    @classmethod
    def of(cls, secret: str) -> "Digest":
        """`surrogatepass` keeps undecodable header bytes out of an exception message."""
        return cls(sha256(secret.encode("utf-8", "surrogatepass")).digest())

    def matches(self, other: "Digest") -> bool:
        return compare_digest(self._value, other._value)

    def __repr__(self) -> str:
        return "Digest(redacted)"

    def __deepcopy__(self, memo: object) -> "Digest":
        return self  # dataclasses.asdict copies its values, so its result holds this object.

    def __reduce_ex__(self, protocol: object) -> str:
        raise TypeError("a credential digest cannot be serialized")


@dataclass(frozen=True, slots=True)
class Credential:
    """One generation of a device credential, valid in `[from_ms, until_ms)`."""

    digest: Digest
    generation: int
    from_ms: int
    until_ms: int

    def __post_init__(self) -> None:
        require_integers(self.generation, self.from_ms, self.until_ms)
        if self.generation < 1:
            raise ValueError("generations start at 1")
