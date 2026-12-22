"""Numeric device reports under a process-local session number, ready for PR-002."""

from collections.abc import Mapping
from dataclasses import dataclass

from mikrobi.metrics.trace import MAX_US, Trace

REVISION = "metrics-v1.0"
U32 = 2**32 - 1
JSON_SAFE = 2**53 - 1
type Range = tuple[int, int]
type Report = dict[str, object]

OFFSET: Range = (1, MAX_US + 1)
DURATION: Range = (0, MAX_US)
SIZE: Range = (0, 1 << 40)
COUNT: Range = (0, U32)
# ENV-6. A test pins these tables to contracts/v1/telemetry.json, order of the codes included.
BOOT: dict[str, Range] = dict.fromkeys(
    (
        "device_reset",
        "device_app_entry",
        "device_first_visible_flush",
        "device_codec_ready",
        "device_first_clean_pcm",
        "device_wake_ready",
        "device_association_complete",
        "device_hello_complete",
    ),
    OFFSET,
)
GAUGES: dict[str, Range] = {
    **dict.fromkeys(
        (
            "device_queue_age_us",
            "cpu_wall_delta_us",
            "cpu_task_delta_us",
            "cpu_core0_idle_delta_us",
            "cpu_core1_idle_delta_us",
        ),
        DURATION,
    ),
    **dict.fromkeys(
        (
            "stack_minimum_headroom_bytes",
            "internal_free_bytes",
            "internal_minimum_bytes",
            "internal_largest_bytes",
            "internal_dma_free_bytes",
            "internal_dma_minimum_bytes",
            "internal_dma_largest_bytes",
            "psram_free_bytes",
            "psram_minimum_bytes",
            "psram_largest_bytes",
        ),
        SIZE,
    ),
    **dict.fromkeys(
        (
            "queue_high_water",
            "lost_capture_blocks",
            "sample_gaps",
            "drops",
            "underruns",
            "stale_outputs",
            "stale_effects",
            "timeouts",
        ),
        COUNT,
    ),
}
RECONNECT_CAUSES = (
    "boot",
    "idle",
    "sleep",
    "shutdown",
    "update",
    "reconnect",
    "transport_lost",
    "ack_timeout",
    "protocol_error",
    "policy",
    "overload",
)
FAULT_PHASES = (
    "admission",
    "capture",
    "endpoint",
    "asr",
    "speaker",
    "model",
    "tool",
    "tts",
    "send",
    "playout",
    "drain",
    "abort",
    "health",
)
CODES: dict[str, Range] = {
    "reconnect_cause": (1, len(RECONNECT_CAUSES)),
    "fault_phase": (1, len(FAULT_PHASES)),
}
MARKS: dict[str, Range] = dict.fromkeys(
    (
        "device_wake_detected",
        "device_button_received",
        "device_feedback_requested",
        "device_cue_submitted",
        "device_resume_requested",
        "device_listen_started",
        "device_playback_drained",
        "device_capture_eligible",
        "device_vad_started",
        "device_vad_ended",
        "device_preroll_start",
        "device_first_encode_ready",
        "device_first_uplink_write",
        "device_first_downlink_accepted",
        "device_first_downlink_decoded",
        "device_first_pcm_submitted",
        "device_tx_progress",
        "device_abort_received",
        "device_abort_last_old_pcm",
        "device_abort_output_dropped",
        "device_abort_turn_fenced",
        "device_abort_local_work_stopped",
    ),
    OFFSET,
)


def _number(value: object, limits: Range) -> int:
    if type(value) is not int or not limits[0] <= value <= limits[1]:
        raise ValueError("invalid telemetry")
    return value


def _closed(values: object, allowed: Mapping[str, Range]) -> dict[str, int]:
    """Copy a flat object. Neither its keys nor its values ever reach an error text."""
    if not isinstance(values, dict) or not values.keys() <= allowed.keys():
        raise ValueError("invalid telemetry")
    return {name: _number(value, allowed[name]) for name, value in values.items()}


@dataclass(frozen=True, slots=True)
class Media:
    """The packet that both ends name, so that PR-002 can pair their records of a turn."""

    stream: int
    sequence: int
    start: int
    count: int

    def __post_init__(self) -> None:
        _number(self.stream, (1, U32))
        _number(self.sequence, COUNT)
        _number(self.start, COUNT)
        _number(self.count, (1, U32 - self.start))

    def fields(self) -> Report:
        up = self.stream % 2 == 1
        return {
            "stream": self.stream,
            "sequence": self.sequence,
            "samples": {
                "domain": "capture" if up else "playout",
                "start": self.start,
                "count": self.count,
                "rate_hz": 16_000 if up else 24_000,
            },
        }


@dataclass(frozen=True, slots=True)
class Health:
    """`record` fits PR-002. It has no field for the codes, so they stay beside it."""

    record: Report
    codes: dict[str, int]


class Telemetry:
    """One per session. `session` is a counter of this process, never derived from an identity.

    Inv: every method validates completely before it changes or returns anything.
    """

    def __init__(self, session: int) -> None:
        self.session = session
        self._uptime = 0

    def health(self, uptime_ms: object, counters: object) -> Health:
        """SES-4: the uptime never decreases in a session."""
        uptime = _number(uptime_ms, (self._uptime, JSON_SAFE))
        values = _closed(counters, {**BOOT, **GAUGES, **CODES})
        self._uptime = uptime
        record: Report = {
            "revision": REVISION,
            "session": self.session,
            "markers": {"device": {k: v for k, v in values.items() if k in BOOT}},
            "counters": {k: v for k, v in values.items() if k in GAUGES},
        }
        return Health(record, {k: v for k, v in values.items() if k in CODES})

    def timing(self, turn: object, retired: int, marks: object, media: Media | None) -> Report:
        """SES-4. `retired` is the latest turn that the device can know to be over."""
        record: Report = {
            "revision": REVISION,
            "session": self.session,
            "turn": _number(turn, (1, retired)),
            "markers": {"device": _closed(marks, MARKS)},
        }
        return record | (media.fields() if media else {})

    def server_record(self, turn: int, trace: Trace, media: Media | None) -> Report:
        record: Report = {"session": self.session, "turn": turn, **trace.snapshot()}
        return record | (media.fields() if media else {})
