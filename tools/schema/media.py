"""Static MED-1 through MED-3 checks. PR-005 owns stream lifetime and continuity."""

from binascii import unhexlify

from tools.schema.validator import ContractError, Object, canonical, require


def validate_layout(layout: Object) -> None:
    """Check the declaration against the frozen wire table independently of the lock."""
    u32 = 2**32 - 1
    fields = [
        ("kind", 1, 1, 1),
        ("flags", 1, 0, 1),
        ("reserved", 2, 0, 0),
        ("stream", 4, 1, u32),
        ("seq", 4, 0, u32 - 1),
        ("sample", 4, 0, u32),
    ]
    expected: Object = dict(
        byte_order="big",
        header_bytes=16,
        final_mask=1,
        channels=1,
        pcm_sample_bytes=2,
        payload_min=1,
        cap_min=512,
        cap_max=1275,
        stream_step=2,
        fields=[],
        directions={},
    )
    offset = 0
    for name, width, low, high in fields:
        expected["fields"].append(
            dict(field=name, offset=offset, width=width, minimum=low, maximum=high)
        )
        offset += width
    for way, sender, first, hz in [("up", "D", 1, 16000), ("down", "S", 2, 24000)]:
        expected["directions"][way] = dict(
            sender=sender,
            first_stream=first,
            parity=first % 2,
            rate_hz=hz,
            samples={str(ms): hz * ms // 1000 for ms in (20, 40, 60)},
        )
    require(canonical(layout) == canonical(expected), "binary layout")


def header(layout: Object, raw: bytes) -> dict[str, int]:
    require(len(raw) >= layout["header_bytes"], "short header")
    fields = {}
    for entry in layout["fields"]:
        start = entry["offset"]
        value = int.from_bytes(raw[start : start + entry["width"]], layout["byte_order"])
        fields[entry["field"]] = value
    return fields


def _opus(payload: bytes, duration: int) -> bool:
    """Inspect the PR-005 synthetic TOCs (one frame or equal-size frames)."""
    if not payload or payload[0] & 4:
        return False
    toc = payload[0]
    frame_ms = {8: 10, 9: 20, 10: 40, 11: 60, 27: 20}.get(toc >> 3)
    count, start = 1, 1
    match toc & 3:
        case 1:
            count = 2
        case 2:
            return False
        case 3:
            if len(payload) < 2 or not 1 <= payload[1] <= 48:
                return False
            count, start = payload[1], 2
    return (
        frame_ms is not None
        and frame_ms * count == duration
        and (len(payload) - start) % count == 0
    )


def _defect(layout: Object, raw: bytes, way: str, profile: Object, discard: bool) -> str | None:
    size = layout["header_bytes"]
    if len(raw) > size + profile.get("max_payload", layout["cap_max"]):
        return "ENV-1"
    if len(raw) < size:
        return "MED-1"
    fields = header(layout, raw)
    for entry in layout["fields"][:3]:
        if not entry["minimum"] <= fields[entry["field"]] <= entry["maximum"]:
            return "MED-1"
    direction = layout["directions"][way]
    if (
        fields["stream"] < direction["first_stream"]
        or fields["stream"] % layout["stream_step"] != direction["parity"]
    ):
        return "IDS-3"
    # Retired streams can carry arbitrary payloads, even a stereo fixture.
    if (
        not discard
        and profile
        and (len(raw) < size + layout["payload_min"] or not _opus(raw[size:], profile[way]))
    ):
        return "MED-3"
    return None


def check_packet(
    layout: Object, raw: bytes, way: str, profile: Object, expected: Object, denial: str | None
) -> None:
    result = expected["result"]
    require(profile or denial == "NEG-1", "missing media profile")
    defect = _defect(layout, raw, way, profile, result == "discard")
    require(defect == denial if denial != "NEG-1" else defect is None, "binary outcome")
    if result in ("close", "discard"):
        return
    fields = header(layout, raw)
    duration = profile[way]
    samples = layout["directions"][way]["samples"][str(duration)]
    end = fields["sample"] + samples
    if result == "cancel_turn":
        return
    require(
        fields["seq"] <= layout["fields"][4]["maximum"] and end <= layout["fields"][5]["maximum"],
        "binary overflow",
    )
    if result == "accept":
        media = dict(
            stream=fields["stream"],
            seq=fields["seq"],
            sample=fields["sample"],
            final=bool(fields["flags"] & layout["final_mask"]),
            payload_bytes=len(raw) - layout["header_bytes"],
            duration_ms=duration,
            samples=samples,
            end=end,
        )
        require(canonical(expected["media"]) == canonical(media), "binary declaration")


def check_committed_media(layout: Object, message: Object, sender: str, profile: Object) -> None:
    """Rebuild the decoded unblock entry so normal sent-packet checks apply."""
    require(
        message.keys() == {"type", "stream", "seq", "sample", "final", "payload"},
        "committed media members",
    )
    require(message["type"] == "media" and type(message["final"]) is bool, "committed media flags")
    require(isinstance(message["payload"], str), "committed media payload")
    try:
        payload = unhexlify(message["payload"])
    except ValueError:
        raise ContractError("committed media hex") from None

    fields = dict(
        message, kind=1, flags=layout["final_mask"] if message["final"] else 0, reserved=0
    )
    raw = bytearray()
    for entry in layout["fields"]:
        value = fields[entry["field"]]
        require(
            type(value) is int and entry["minimum"] <= value <= entry["maximum"],
            "committed media field",
        )
        raw.extend(value.to_bytes(entry["width"], layout["byte_order"]))
    way = "up" if sender == "D" else "down"
    check_packet(layout, bytes(raw) + payload, way, profile, {"result": "sent"}, None)
