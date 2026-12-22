"""Per-attempt server fields. The harness supplies correlation aliases and environment."""

from collections.abc import Iterable
from threading import Lock
from typing import Protocol

SPEECH = (
    "server_packet_received",
    "server_first_usable_pcm",
    "server_endpoint_decided",
    "server_asr_final",
    "server_reply_dispatched",
    "server_first_model_text",
    "server_first_speakable_segment",
    "server_synthesis_requested",
    "server_first_synthesis_pcm",
    "server_first_opus",
    "server_socket_write",
    "server_output_drained",
)
ABORT = (
    "server_abort_received",
    "server_abort_turn_fenced",
    "server_abort_output_dropped",
    "server_abort_local_work_stopped",
)
PROVIDERS = ("asr", "model", "tts", "tool")
MARKERS = {
    *SPEECH,
    *ABORT,
    "server_upgrade_complete",
    "server_hello_complete",
    "server_speaker_wait_started",
    "server_speaker_wait_finished",
    "server_workers_reclaimed",
    "server_queue_sampled",
    "server_loop_sampled",
    "server_resources_sampled",
    *(f"server_{p}_cancel_{step}" for p in PROVIDERS for step in ("acknowledged", "completed")),
}
MAX_US = 604_800_000_000
MAXIMUM = {
    "rss_bytes": 1 << 40,
    "server_queue_age_us": MAX_US,
    "event_loop_lag_us": MAX_US,
    **dict.fromkeys(
        (
            "queue_high_water",
            "active_workers",
            "drops",
            "timeouts",
            "stale_outputs",
            "stale_effects",
            "clipped_prefixes",
            "sample_gaps",
        ),
        2**32 - 1,
    ),
}


class Timeline(Protocol):
    @property
    def now(self) -> int: ...


class Trace:
    """Pre: one monotonic origin and attempt. Only refusals and remote
    observations may arrive from workers. Neither can schedule effects.

    Post: first observation wins. Unobserved applicable stages remain null.
    Inv: exported fields are detached, bounded and contain no caller-defined keys.
    """

    def __init__(self, clock: Timeline, applicable: Iterable[str] = SPEECH) -> None:
        self._clock = clock
        self._lock = Lock()
        self._last_media: int | None = None
        self._last = 0
        self._marks: dict[str, int | None] = {}
        self._counts: dict[str, int] = {}
        self._anchor: int | None = None
        self._samples: dict[str, int] = {}
        self.expect(applicable)

    @property
    def markers(self) -> dict[str, int | None]:
        with self._lock:
            marks = self._marks.copy()
        dispatches = [
            marks.get(f"server_{p}_cancel_dispatched")
            for p in PROVIDERS
            if any(name.startswith(f"server_{p}_cancel_") for name in marks)
        ]
        if dispatches:
            observed = [stamp for stamp in dispatches if stamp is not None]
            marks["server_cancel_dispatch_complete"] = (
                max(observed) if len(observed) == len(dispatches) else None
            )
        return marks

    @property
    def counters(self) -> dict[str, int]:
        with self._lock:
            return self._counts.copy()

    def expect(self, names: Iterable[str]) -> None:
        for name in names:
            if type(name) is not str or name not in MARKERS:
                raise ValueError("invalid marker")
            self._marks.setdefault(name, None)
            if name == "server_endpoint_decided":
                self._marks.setdefault("server_last_voiced_sample", None)

    def _stamp(self) -> int:
        now = self._clock.now
        if type(now) is not int or not self._last <= now <= MAX_US:
            raise ValueError("invalid monotonic clock")
        self._last = now
        return now + 1

    def mark(self, name: str, *, sample: int | None = None) -> None:
        """Bind usable PCM once. At endpoint omit the sample on any discontinuity."""
        if sample is not None and (
            name not in ("server_first_usable_pcm", "server_endpoint_decided")
            or type(sample) is not int
            or not 0 <= sample < 2**32
        ):
            raise ValueError("invalid sample")
        self.expect((name,))
        stamp = self._stamp()
        if self._marks[name] is None:
            self._marks[name] = stamp
            if name == "server_first_usable_pcm":
                self._anchor = sample
            elif name == "server_endpoint_decided":
                self._project(sample, stamp)

    def _project(self, voiced: int | None, endpoint: int) -> None:
        pcm = self._marks.get("server_first_usable_pcm")
        if pcm is None or self._anchor is None or voiced is None or voiced < self._anchor:
            return
        offset = pcm + (voiced - self._anchor) * 1_000_000 // 16_000
        if offset <= endpoint:
            self._marks["server_last_voiced_sample"] = offset
            self._samples = {"anchor": self._anchor, "last_voiced": voiced}

    def dispatch(self, provider: str, sent: bool) -> None:
        """One observation per applicable class after the last required dispatch."""
        if provider not in PROVIDERS or self._marks.get("server_abort_received") is None:
            raise ValueError("invalid dispatch")
        prefix = f"server_{provider}_cancel_"
        self.expect((prefix + "acknowledged", prefix + "completed"))
        self._marks[prefix + "dispatched"] = self._stamp() if sent else None

    def post_cancel(self, provider: str, step: str) -> bool:
        """Bounded first observation. Never move the loop's monotonic cursor."""
        if provider not in PROVIDERS or step not in ("acknowledged", "completed"):
            return False
        name = f"server_{provider}_cancel_{step}"
        with self._lock:
            if self._marks.get(name) is not None:
                return False
            now = self._clock.now
            if type(now) is not int or not 0 <= now <= MAX_US:
                return False
            self._marks[name] = now + 1
            return True

    def media_written(self) -> None:
        """Keep the last successful reply drain until the producer is done."""
        self.mark("server_socket_write")
        self._last_media = self._last + 1

    def finish_output(self) -> None:
        if self._last_media is not None and "server_output_drained" in self._marks:
            self._marks["server_output_drained"] = self._last_media

    def sample(self, name: str, value: int) -> None:
        if (
            type(name) is not str
            or type(value) is not int
            or not 0 <= value <= MAXIMUM.get(name, -1)
        ):
            raise ValueError("invalid counter")
        self._counts[name] = value

    def increment(self, name: str, delta: int = 1) -> None:
        with self._lock:
            self.sample(name, self._counts.get(name, 0) + delta)

    def queue(self, depth: int, age: int) -> None:
        self.sample("queue_high_water", max(depth, self._counts.get("queue_high_water", 0)))
        self.sample("server_queue_age_us", max(age, self._counts.get("server_queue_age_us", 0)))
        self._marks["server_queue_sampled"] = self._stamp()

    def snapshot(self) -> dict[str, object]:
        result: dict[str, object] = {
            "revision": "metrics-v1.0",
            "markers": {"server": self.markers},
            "counters": {"stale_outputs": None, "stale_effects": None, **self.counters},
        }
        if self._samples:
            result["server_capture_samples"] = self._samples.copy()
        return result
