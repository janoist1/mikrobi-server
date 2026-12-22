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
    assert not list(events.feed(b":" + b"x" * (EVENT_BYTES - 3)))
    assert not list(events.feed(b"\r\n\r\n:" + b"x" * (EVENT_BYTES - 1)))
    with pytest.raises(ValueError):
        list(events.feed(b"x"))
