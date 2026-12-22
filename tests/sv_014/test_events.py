"""SSE boundaries must be independent of transport chunking."""

import pytest

from mikrobi.providers.gateway.stream import EVENT_BYTES, Events


@pytest.mark.parametrize("separator", [b"\r", b"\n", b"\r\n"])
def test_split_at_every_byte(separator: bytes) -> None:
    data = separator.join(
        [b"\xef\xbb\xbf:ignore", b"data: a", "data: ő".encode(), b"", b"data:b", b"", b""]
    )
    for cut in range(len(data) + 1):
        events = Events()
        assert [*events.feed(data[:cut]), *events.feed(data[cut:])] == ["a\nő", "b"]


def test_event_limit_includes_fragment_before_terminator() -> None:
    events = Events()
    assert not list(events.feed(b":" + b"x" * (EVENT_BYTES - 5)))
    assert not list(events.feed(b"\r\n\r\n:" + b"x" * (EVENT_BYTES - 1)))
    with pytest.raises(ValueError):
        list(events.feed(b"x"))


@pytest.mark.parametrize("cut", [1, 73, 24576])
def test_wire_event_cap_counts_both_crlf_bytes(cut: int) -> None:
    data = b":\r\n" * 8000 + b"data: [DONE]\r\n\r\n"
    events = Events()
    with pytest.raises(ValueError):
        for i in range(0, len(data), cut):
            assert not list(events.feed(data[i : i + cut]))


def test_final_split_lf_cannot_commit_oversized_event() -> None:
    events = Events()
    assert not list(events.feed(b"data: " + b"x" * (EVENT_BYTES - 9) + b"\r\n\r"))
    with pytest.raises(ValueError):
        list(events.feed(b"\n"))


@pytest.mark.parametrize("tail", [b"", b"data: y\n\n"])
def test_cr_only_at_cap_resolves_on_eof_or_next_event(tail: bytes) -> None:
    events = Events()
    assert not list(events.feed(b":" + b"x" * (EVENT_BYTES - 10) + b"\ndata:x\r\r"))
    assert list(events.feed(tail, eof=not tail)) == (["x", "y"] if tail else ["x"])
