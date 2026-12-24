"""The live provider set with every provider replaced: no key, no network but loopback, no cost.

The Azure SDK is the fake of SV-012 behind the real `serve` and the real link. The gateway and
the synthesis are one local HTTP server. The gateway answers in the exact event order of the
owner's own gateway, with synthetic text.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Thread
from typing import Any

import pytest
from aiohttp import web

from addon.speech.trial import Trial
from addon.v1.__main__ import certify
from addon.v1.clock import Monotonic
from addon.v1.house import House
from addon.v1.listener import listening
from addon.v1.providers import Chosen, find
from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal
from mikrobi.memory.context.digest import SYSTEM, Refused, transcript
from mikrobi.memory.history.memory import SpokenTurn
from mikrobi.providers.asr.azure import load_sdk, serve
from mikrobi.providers.asr.ports import (
    ENDED,
    Emit,
    Event,
    Failure,
    Kind,
    RecognitionError,
)
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, MAX_TOKENS, TALE_TOKENS, TALE_UNITS
from mikrobi.providers.tts.azure import Config as VoiceConfig
from mikrobi.runtime_workers.link import open_link
from mikrobi.storage.store import Place
from tests.harness.clock import Clock
from tests.integration.v1.rig import Tls
from tests.integration.v1.robot import QUIET, VOICE, Robot
from tests.sv_006.test_session import Peer, make
from tests.sv_012.bench import turn
from tests.sv_012.fake_sdk import FakeSdk, SpeechRecognizer
from tools.talk import live as talk

SECRETS = {
    "MIKROBI_TALK_SPEECH_KEY": "syntheticSpeechKey",
    "MIKROBI_TALK_SPEECH_REGION": "synthregion",
    "MIKROBI_TALK_GATEWAY_URL": "https://gateway.invalid/v1/",
    "MIKROBI_TALK_GATEWAY_KEY": "synthetic-gateway-key",
    "MIKROBI_TALK_GATEWAY_MODEL": "synthetic-model",
}
SPEECH, GATEWAY = " ".join(talk.SPEECH), " ".join(talk.GATEWAY)
USAGE = {"prompt_tokens": 40, "completion_tokens": 9, "total_tokens": 49}


@pytest.fixture
def lines(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """What the set reports on stdout."""
    said: list[dict[str, Any]] = []
    monkeypatch.setattr(talk, "report", lambda event, **f: said.append({"event": event, **f}))
    return said


# Settings


def test_settings_make_one_configuration_for_each_provider(lines: list[Any]) -> None:
    made = talk.settings(SECRETS)
    assert (made.recognition.key, made.recognition.region) == ("syntheticSpeechKey", "synthregion")
    assert (made.synthesis.key, made.synthesis.region) == ("syntheticSpeechKey", "synthregion")
    assert made.gateway.endpoint == "https://gateway.invalid/v1/chat/completions"
    assert (made.gateway.key, made.gateway.model) == ("synthetic-gateway-key", "synthetic-model")
    assert not made.gateway.loopback_http and lines == []
    shown = f"{made} {made!r} {made.recognition!r} {made.synthesis!r} {made.gateway!r}"
    assert not any(value in shown for value in SECRETS.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [True, False])
@pytest.mark.parametrize("name", SECRETS)
async def test_missing_setting_is_named(
    name: str, empty: bool, lines: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = {key: value for key, value in SECRETS.items() if key != name}
    monkeypatch.setattr(talk, "environ", source | ({name: ""} if empty else {}))
    with pytest.raises(talk.SettingsError, match=f"^missing: {name}, unusable: none$"):
        async with talk.live(Clock()):
            pass
    assert lines == [{"event": "settings_rejected", "missing": name, "unusable": ""}]


@pytest.mark.parametrize(
    "name,value,names",
    [
        ("MIKROBI_TALK_SPEECH_KEY", "bad key", SPEECH),
        ("MIKROBI_TALK_SPEECH_REGION", "evil.example", SPEECH),
        ("MIKROBI_TALK_GATEWAY_URL", "http://127.0.0.1:8080/v1", GATEWAY),
        ("MIKROBI_TALK_GATEWAY_KEY", "bad\r\nkey", GATEWAY),
        ("MIKROBI_TALK_GATEWAY_URL", "https://[gateway.invalid]/v1", GATEWAY),
        ("MIKROBI_TALK_GATEWAY_URL", "https://[:::::]/v1", GATEWAY),
        ("MIKROBI_TALK_GATEWAY_URL", "https://gateway.invalid:443:443/v1", GATEWAY),
        ("MIKROBI_TALK_GATEWAY_URL", "https://gateway.invalid:99999/v1", GATEWAY),
    ],
)
def test_unusable_setting_is_named_and_not_quoted(name: str, value: str, names: str) -> None:
    with pytest.raises(talk.SettingsError) as caught:
        talk.settings(SECRETS | {name: value})
    assert str(caught.value) == f"missing: none, unusable: {names}"
    assert (caught.value.missing, caught.value.unusable) == ("", names)


@pytest.mark.parametrize("value,allowed", [("1", True), ("0", False), ("", False), ("yes", False)])
def test_plain_http_needs_its_own_switch(value: str, allowed: bool, lines: list[Any]) -> None:
    source = SECRETS | {talk.GATEWAY[0]: "http://127.0.0.1:8080/v1", talk.LOOPBACK_HTTP: value}
    if allowed:
        assert talk.settings(source).gateway.endpoint.startswith("http://127.0.0.1:8080/")
    else:
        with pytest.raises(talk.SettingsError):
            talk.settings(source)
    with pytest.raises(talk.SettingsError):
        talk.settings(source | {talk.GATEWAY[0]: "http://192.0.2.7:8080/v1"})


def test_openssl_does_not_inherit_the_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[dict[str, str]] = []

    def run(command: list[str], **options: Any) -> None:
        seen.append(options["env"])
        (tmp_path / "server.key").touch()

    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("addon.v1.__main__.run_process", run)
    certify(tmp_path)
    assert [set(env) for env in seen] == [{"PATH"}]


# Spend


def test_worst_case_stays_below_one_euro() -> None:
    """The table of the package text."""
    written = talk.TURNS * TALE_TOKENS
    model = ((talk.MODEL_UNITS - written) * 5 + written * 25) / 1e6
    heard = talk.RECOGNIZED_US / 3_600e6
    spoken = talk.SYNTHESIZED_CHARS * 16 / 1e6
    assert round(model, 3) == 0.737 and round(heard, 3) == 0.083 and spoken == 0.16
    assert model + heard + spoken < 1
    assert "0.981 EUR" in (talk.__doc__ or "")


def trial(clock: Clock) -> Trial:
    return Trial(
        clock,
        turns=talk.TURNS,
        length_us=talk.LENGTH_US,
        recognized_us=talk.RECOGNIZED_US,
        synthesized_chars=talk.SYNTHESIZED_CHARS,
    )


@pytest.mark.parametrize(
    "used,stops", [(0, False), (ATTEMPT_UNITS - 1, False), (ATTEMPT_UNITS, True)]
)
def test_request_without_an_accepted_report_ends_the_run(
    used: int, stops: bool, lines: list[Any]
) -> None:
    clock, who = Clock(), Admission(DemoPrincipal())
    budget = trial(clock)
    purse = talk.Purse(clock, budget)
    budget.start_turn()
    first = purse.reserve_usage(who, ATTEMPT_UNITS)
    assert first is not None
    assert purse.reserve_usage(who, ATTEMPT_UNITS) is None, "two requests at once"
    assert purse.settle_usage(first, used)
    assert budget.over is purse.stopped is stops
    purse.report("trial_closed")
    units = "unknown" if stops else used
    counts = {"recognized_ms": 0, "synthesized_chars": 0, "model_units": units}
    assert lines == [{"event": "trial_closed", "turns": 1, **counts}]
    assert (purse.reserve_usage(who, ATTEMPT_UNITS) is None) is stops
    purse.report("trial_closed")
    assert lines[1]["model_units"] == "unknown", "the open request may cost anything"


@pytest.mark.parametrize(
    "value,url,unmetered",
    [
        ("1", "http://127.0.0.1:8080/v1", True),
        ("1", "https://[::1]:8080/v1", True),
        ("", "http://127.0.0.1:8080/v1", False),
        ("yes", "http://127.0.0.1:8080/v1", False),
        ("1", "https://gateway.example/v1", False),
        ("1", "https://localhost:8080/v1", False),
        ("1", "https://127.0.0.1.example/v1", False),
        ("1", "https://192.0.2.1/v1", False),
    ],
)
def test_only_a_literal_loopback_gateway_may_be_unmetered(
    value: str, url: str, unmetered: bool
) -> None:
    source = {**SECRETS, talk.LOOPBACK_HTTP: "1", talk.UNMETERED: value}
    assert talk.settings({**source, "MIKROBI_TALK_GATEWAY_URL": url}).unmetered is unmetered


def test_unmetered_run_ends_at_its_request_limit(lines: list[Any]) -> None:
    clock, who = Clock(), Admission(DemoPrincipal())
    budget = trial(clock)
    purse = talk.Purse(clock, budget, unmetered=True)
    budget.start_turn()
    for _ in range(talk.REQUESTS):
        assert not budget.over and not purse.stopped
        asked = purse.reserve_usage(who, ATTEMPT_UNITS)
        assert asked is not None
        assert purse.reserve_usage(who, ATTEMPT_UNITS) is None, "two requests at once"
        assert purse.settle_usage(asked, ATTEMPT_UNITS)
    assert budget.over and purse.stopped and purse.reason == "limit"
    assert purse.reserve_usage(who, ATTEMPT_UNITS) is None
    purse.report("trial_closed")
    assert lines[0]["turns"] == 1 and lines[0]["model_units"] == "unknown"


def test_unmetered_gateway_that_does_report_is_counted(lines: list[Any]) -> None:
    clock = Clock()
    purse = talk.Purse(clock, trial(clock), unmetered=True)
    asked = purse.reserve_usage(Admission(DemoPrincipal()), ATTEMPT_UNITS)
    assert asked is not None and purse.settle_usage(asked, 49)
    purse.report("trial_closed")
    assert lines[0]["model_units"] == 49


def test_run_ends_when_the_rest_does_not_pay_for_a_tale() -> None:
    clock = Clock()
    budget = trial(clock)
    purse = talk.Purse(clock, budget)
    spent = 0
    while not budget.over:
        budget.start_turn()
        asked = purse.reserve_usage(Admission(DemoPrincipal()), TALE_UNITS)
        assert asked is not None, "a turn started that could not ask"
        assert purse.settle_usage(asked, TALE_UNITS - 1)
        spent += TALE_UNITS - 1
    assert spent <= talk.MODEL_UNITS and purse.stopped and purse.reason == "limit"


def test_last_turn_may_still_ask() -> None:
    clock = Clock()
    budget = trial(clock)
    purse = talk.Purse(clock, budget)
    for _ in range(talk.TURNS):
        assert not budget.over
        budget.start_turn()
        asked = purse.reserve_usage(Admission(DemoPrincipal()), ATTEMPT_UNITS)
        assert asked is not None and purse.settle_usage(asked, 5_000)
    assert budget.over and not purse.stopped


# A stalled service connection


class Taking:
    """A recognizer like the SDK: it takes everything and says nothing by itself."""

    def __init__(self) -> None:
        self.taken = 0
        self.emit: Emit = lambda event: None

    async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
        self.emit = emit

    async def write(self, pcm: bytes) -> None:
        self.taken += len(pcm)

    async def end(self) -> None: ...

    def close(self) -> None: ...


async def feed(watched: talk.Watched, pcm: bytes, ms: int) -> None:
    for _ in range(ms // 20):
        await watched.write(pcm)


@pytest.mark.asyncio
async def test_speech_without_a_sign_of_life_fails_after_the_window() -> None:
    async with turn() as t:
        watched, heard = talk.Watched(t.session, Taking()), list[Event]()
        await watched.begin((), heard.append)
        await feed(watched, QUIET, 20_000)
        await feed(watched, VOICE, talk.STALL_US // 1_000)
        with pytest.raises(RecognitionError) as caught:
            await feed(watched, VOICE, 60)
        assert caught.value.failure is Failure.STALLED
        assert t.session.trace.counters["timeouts"] == 1
        assert heard == []


@pytest.mark.asyncio
@pytest.mark.parametrize("event", [Event(Kind.PARTIAL, "igen", 1), Event(Kind.FINAL, "", 1), ENDED])
async def test_any_sign_of_life_ends_the_watch(event: Event) -> None:
    taking = Taking()
    watched, heard = talk.Watched(make(Peer(), Clock()), taking), list[Event]()
    await watched.begin((), heard.append)
    await feed(watched, VOICE, 2_900)
    taking.emit(event)
    await feed(watched, VOICE, 20_000)
    await watched.begin((), heard.append)  # The retry gets everything at once.
    await feed(watched, VOICE, 20_000)
    assert heard == [event] and taking.taken == 42_900 * 32


# The whole set behind the real server


class Child:
    """The worker process as a thread: the real `serve` at the real link, with a fake SDK."""

    def __init__(self, sdk: FakeSdk) -> None:
        self.link, self._pipe = open_link()
        self._thread = Thread(target=serve, args=(self._pipe, lambda: sdk), daemon=True)

    def start(self) -> None:
        self._thread.start()

    async def entered(self) -> bool:
        return True

    def terminate(self) -> None: ...

    def kill(self) -> None:
        self.link.close()  # The thread sees the end of the stream.

    async def wait(self) -> int:
        if self._thread.ident is not None:  # A spare child is reaped without a start.
            await asyncio.to_thread(self._thread.join)
        self._pipe.close()
        self.link.finish()
        return 0


class Cloud:
    """One local server for the gateway and the synthesis."""

    def __init__(self) -> None:
        self.usage: dict[str, int] | None = None
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.spoken: list[str] = []
        self.speech_keys: set[str] = set()
        self.answers = True  # The speech service gives results.
        self.recognizers: list[SpeechRecognizer] = []

    def arm(self, recognizer: SpeechRecognizer) -> None:
        self.recognizers.append(recognizer)

        def close() -> None:
            recognizer.text("RecognizedSpeech", "Milyen a hold?", 0, 600)
            recognizer.session_stopped.fire()

        if self.answers:
            recognizer.stream.on_close = close

    async def chat(self, request: web.Request) -> web.StreamResponse:
        self.asked.append((request.headers["Authorization"], await request.json()))
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        deltas = ({"role": "assistant"}, {"content": "A hold "}, {"content": "kerek."})
        for delta in deltas:
            await self._chunk(response, delta, None)
        await self._chunk(response, {}, "stop")
        if self.usage is not None:
            silent = [{"index": 0, "delta": {}}]
            data = json.dumps({"choices": silent, "usage": self.usage})
            await response.write(f"data: {data}\n\n".encode())
        await response.write(b"data: [DONE]\n\n")
        return response

    async def _chunk(
        self, response: web.StreamResponse, delta: dict[str, str], finish: str | None
    ) -> None:
        body = {
            "id": "chatcmpl-0",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "synthetic-model",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        await response.write(f"data: {json.dumps(body)}\n\n".encode())

    async def speak(self, request: web.Request) -> web.StreamResponse:
        self.speech_keys.add(request.headers["Ocp-Apim-Subscription-Key"])
        self.spoken.append(await request.text())
        return web.Response(body=bytes(4_800), content_type="audio/basic")


class Room:
    def __init__(self, robot: Robot, cloud: Cloud) -> None:
        self.robot, self.cloud = robot, cloud

    async def until(self, done: Callable[[], bool]) -> None:
        async with asyncio.timeout(8):
            while not done():
                self.robot.render(report=True)
                await asyncio.sleep(0.005)

    async def ask(self, ms: int = 600) -> str:
        """One manual question. The last word of the server about its turn."""
        robot = self.robot
        robot.log.clear()
        robot.listen("manual")
        for _ in range(ms // 20):
            if not robot.speak(voiced=True):
                break
            await asyncio.sleep(0.002)
        if robot.device.streams["up"] is not None:
            robot.stop()
        await self.until(lambda: bool({"turn_end", "cancel"} & set(robot.flow)))
        return robot.flow[-1]


@asynccontextmanager
async def room(patch: pytest.MonkeyPatch, tls: Tls) -> AsyncIterator[Room]:
    cloud, children = Cloud(), list[Child]()

    async def warm(work: object, hook: object, *, linked: bool) -> Child:
        assert work is serve and hook is load_sdk and linked
        children.append(Child(FakeSdk(cloud.arm)))
        return children[-1]

    app = web.Application()
    app.router.add_post("/v1/chat/completions", cloud.chat)
    app.router.add_post("/speech", cloud.speak)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
    for name, value in SECRETS.items():
        patch.setenv(name, value)
    patch.setenv(talk.GATEWAY[0], f"{base}/v1")
    patch.setenv(talk.LOOPBACK_HTTP, "1")
    patch.setattr(VoiceConfig, "url", f"{base}/speech")
    patch.setattr("mikrobi.runtime_workers.pool.prewarm", warm)
    patch.setattr(talk, "LOOK_US", 1_000)
    client, server = tls
    house = House(1, 1)
    try:
        async with listening(house, server, talk.live, Monotonic()) as listener:
            robot = Robot(listener.authority, house.robots[0].secret, client)
            made = Room(robot, cloud)
            assert await robot.dial() == 101
            robot.hello()
            await made.until(lambda: robot.device.state == "open")
            try:
                yield made
                assert robot.stale == [] and listener.failures == 0
            finally:
                robot.socket.transport.abort()
                await robot.socket.lost.wait()
    finally:
        await runner.cleanup()
    for child in children:
        assert child.link._sock is None


def private(lines: list[dict[str, Any]]) -> None:
    shown = json.dumps(lines, ensure_ascii=False)
    assert not any(value in shown for value in (*SECRETS.values(), "hold", "127.0.0.1"))


@pytest.mark.asyncio
async def test_conversation_over_the_whole_set(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, lines: list[dict[str, Any]]
) -> None:
    async with room(monkeypatch, loopback_tls) as made:
        made.cloud.usage = USAGE
        for _ in range(3):  # More than CHILDREN, so a replaced child serves too.
            assert await made.ask() == "turn_end"
            assert made.robot.last("turn_end")["outcome"] == "ok"
        cloud = made.cloud
        assert len(cloud.asked) == 3 and len(cloud.recognizers) == 3
        for authorization, body in cloud.asked:
            assert authorization == f"Bearer {SECRETS['MIKROBI_TALK_GATEWAY_KEY']}"
            assert body["model"] == "synthetic-model" and body["max_tokens"] == MAX_TOKENS
            assert "tools" not in body, "a household tool was offered"
        assert cloud.speech_keys == {SECRETS["MIKROBI_TALK_SPEECH_KEY"]}
        assert all("A hold kerek." in text for text in cloud.spoken)
        config = cloud.recognizers[0].config
        assert (config.subscription, config.region) == ("syntheticSpeechKey", "synthregion")
        assert lines == []
    assert [line["event"] for line in lines] == ["trial_closed"]
    assert lines[0]["turns"] == 3 and lines[0]["model_units"] == 3 * 49
    assert lines[0]["synthesized_chars"] == 3 * 2 * len("A hold kerek.")
    assert 0 < lines[0]["recognized_ms"] <= 1_800
    private(lines)


@pytest.mark.asyncio
async def test_notes_of_a_day_over_the_whole_set(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, lines: list[dict[str, Any]]
) -> None:
    sets: list[Chosen] = []
    live = talk.live

    @asynccontextmanager
    async def kept(clock: Any) -> AsyncIterator[Chosen]:
        async with live(clock) as chosen:
            sets.append(chosen)
            yield chosen

    monkeypatch.setattr(talk, "live", kept)
    async with room(monkeypatch, loopback_tls) as made:
        made.cloud.usage = USAGE
        assert (ask := sets[0].digest) is not None
        text = transcript([SpokenTurn(str(n), 0, 'ű"' * 150, "ő" * 160) for n in range(40)])
        for _ in range(talk.DIGESTS):
            assert "hold" in await ask(Place("h1", "h1d1"), SYSTEM, text)
        with pytest.raises(Refused):
            await ask(Place("h1", "h1d1"), SYSTEM, text)
        assert await made.ask() == "turn_end"
        assert len(made.cloud.asked) == talk.DIGESTS + 1
        assert made.cloud.asked[0][1]["messages"] == [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": text},
        ]
    assert lines[0]["model_units"] == 49 * (talk.DIGESTS + 1) and lines[0]["turns"] == 1


@pytest.mark.asyncio
async def test_gateway_that_reports_no_usage_gets_one_request(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, lines: list[dict[str, Any]]
) -> None:
    """The exact stream of the owner's gateway today. Its answer is heard, then the run ends."""
    async with room(monkeypatch, loopback_tls) as made:
        assert await made.ask() == "turn_end"
        assert made.robot.last("turn_end")["outcome"] == "ok"
        await made.until(lambda: bool(lines))
        assert lines == [{"event": "trial_over"}]
        assert await made.ask() == "cancel"
        assert made.robot.last("cancel")["reason"] == "timeout"
        assert len(made.cloud.asked) == 1 and len(made.cloud.recognizers) == 1
    assert lines[-1]["turns"] == 1 and lines[-1]["model_units"] == "unknown"
    assert (lines[-1]["event"], lines[-1]["reason"]) == ("trial_closed", "usage")
    private(lines)


@pytest.mark.asyncio
async def test_unmetered_loopback_gateway_may_go_on(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, lines: list[dict[str, Any]]
) -> None:
    """The same stream with the owner's exception: a follow-up is possible."""
    monkeypatch.setenv(talk.UNMETERED, "1")
    async with room(monkeypatch, loopback_tls) as made:
        for _ in range(3):
            assert await made.ask() == "turn_end"
            assert made.robot.last("turn_end")["outcome"] == "ok"
        assert len(made.cloud.asked) == 3 and lines == []
    assert lines[-1]["turns"] == 3 and lines[-1]["model_units"] == "unknown"
    private(lines)


@pytest.mark.asyncio
async def test_stalled_service_fails_the_turn_while_the_user_speaks(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, lines: list[dict[str, Any]]
) -> None:
    async with room(monkeypatch, loopback_tls) as made:
        made.cloud.answers, made.cloud.usage = False, USAGE
        assert await made.ask(6_000) == "cancel"
        assert made.robot.last("cancel")["reason"] == "timeout"
        assert made.cloud.asked == []
        made.cloud.answers = True
        assert await made.ask() == "turn_end"
        assert made.robot.last("turn_end")["outcome"] == "ok"
    assert 3_000 <= lines[-1]["recognized_ms"] < 4_600


def test_the_server_finds_the_set_by_its_name() -> None:
    assert find("tools.talk.live:live") is talk.live
