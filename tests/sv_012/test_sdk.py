"""The pinned speech SDK: offline import smoke, and the gates that keep it exact and contained."""

import copy
import sys
from collections.abc import Callable, Iterator
from importlib.metadata import Distribution, PackageNotFoundError
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from mikrobi.providers.asr.azure import Sdk, build, load_sdk
from tools.gates import dependencies, network
from tools.gates.dependencies import PACKAGE_TERMS, load, validate_lock, validate_terms
from tools.gates.inventory import ROOT
from tools.gates.network import NetworkBlocked, speech_library
from tools.gates.source import SPEECH_ADAPTER, check_edges

SDK = "azure-cognitiveservices-speech"
POLICY = "docs/quality/dependencies.toml"
TERMS = PACKAGE_TERMS[SDK][0]
START = "recognizer_start_continuous_recognition_async"


@pytest.fixture
def sdk() -> Iterator[Sdk]:
    """The real module, removed afterwards so that no other test finds it loaded."""
    library = SimpleNamespace(_name=speech_library())
    # Without the guard a mistake here would reach the provider, so its absence fails first.
    with pytest.raises(NetworkBlocked, match=START):
        sys.audit("ctypes.dlsym", library, START)
    before = set(sys.modules)
    yield load_sdk()
    for name in set(sys.modules) - before:
        if name.partition(".")[0] == "azure":
            del sys.modules[name]


def test_pinned_sdk_builds_the_recognizer_offline(sdk: Sdk) -> None:
    """The guard refuses the start of a recognition, so this also fails if `build` starts one."""
    stream, recognizer = build(sdk, "syntheticKey1", "westeurope", ("Mikrobi", "Kék Hold"))
    # The values come back from the native library.
    names, properties = sdk.PropertyId, recognizer.properties
    for name, value in (
        (names.SpeechServiceConnection_RecoLanguage, "hu-HU"),
        (names.SpeechServiceConnection_Region, "westeurope"),
        (names.SpeechServiceConnection_EnableAudioLogging, "false"),
        (names.Speech_SegmentationSilenceTimeoutMs, "600"),
    ):
        assert properties.get_property(name) == value
    for signal in ("recognizing", "recognized", "canceled", "session_stopped"):
        getattr(recognizer, signal).connect(lambda _: None)
    stream.write(bytes(640))
    stream.close()
    assert not {"requests", "certifi", "urllib3"} & sys.modules.keys()


def test_real_recognition_cannot_start(sdk: Any) -> None:
    """The audit hook cannot see native sockets, so the SDK functions that open them are refused."""
    _, recognizer = build(sdk, "syntheticKey1", "westeurope", ())
    for start in (
        recognizer.start_continuous_recognition_async,
        recognizer.recognize_once_async,
        recognizer.recognize_once,
        lambda: sdk.Connection.from_recognizer(recognizer),
        lambda: sdk.SpeechSynthesizer(sdk.SpeechConfig("syntheticKey1", "westeurope"), None),
    ):
        with pytest.raises(NetworkBlocked, match="test speech SDK call"):
            start()
    # Another library may use any name.
    sys.audit("ctypes.dlsym", SimpleNamespace(_name="other"), START)


def altered(change: str, monkeypatch: pytest.MonkeyPatch) -> None:
    library = Path(speech_library())
    read, listing = Path.read_bytes, Path.rglob
    if change == "version":
        monkeypatch.setattr(Distribution, "version", "1.53.1")
    elif change == "extra library":
        added = library.parent / "nested/libextra.so.1"
        monkeypatch.setattr(Path, "rglob", lambda path, glob: [*listing(path, glob), added])
        monkeypatch.setattr(Path, "read_bytes", lambda p: b"" if p == added else read(p))
    else:
        core = change == "core library"
        monkeypatch.setattr(
            Path,
            "read_bytes",
            lambda p: b"changed"
            if p.parent == library.parent and (p == library) is core
            else read(p),
        )


@pytest.mark.parametrize("change", ["version", "core library", "neighbor library", "extra library"])
def test_changed_sdk_is_not_loaded(monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    altered(change, monkeypatch)
    with pytest.raises(ValueError, match="unapproved speech SDK"):
        speech_library()


def test_missing_extra_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(network, "distribution", Mock(side_effect=PackageNotFoundError))
    with pytest.raises(ValueError, match="--extra speech"):
        speech_library()


def test_native_load_is_file_and_library_scoped() -> None:
    name = speech_library()

    def emit(target: object) -> None:
        sys.audit("ctypes.dlopen", target)

    def probe(path: str, target: object) -> None:
        exec(compile("emit(target)", str(ROOT / path), "exec"), {"emit": emit, "target": target})

    probe(SPEECH_ADAPTER, name)
    neighbor = "src/mikrobi/providers/asr/worker.py"
    for path, target in (
        (neighbor, name),
        ("src/mikrobi/media/codec/opus.py", name),
        (SPEECH_ADAPTER, network.opus_library()),
        (SPEECH_ADAPTER, None),
        (SPEECH_ADAPTER, Path(name).name),
        (SPEECH_ADAPTER, str(Path("elsewhere") / Path(name).name)),
    ):
        with pytest.raises(NetworkBlocked):
            probe(path, target)
    with pytest.raises(NetworkBlocked):
        emit(name)


@pytest.mark.parametrize("name", ["azure.py", "worker.py"])
def test_static_sdk_import_is_refused(tmp_path: Path, name: str) -> None:
    """The image has no SDK, so an import at module level would break its startup."""
    quality = load("pyproject.toml")["tool"]["mikrobi"]["quality"]
    path = Path(SPEECH_ADAPTER).with_name(name)
    grants = {SPEECH_ADAPTER: quality["adapter_imports"][SPEECH_ADAPTER]}
    (tmp_path / path.parent).mkdir(parents=True)
    (tmp_path / path).write_text("import azure.cognitiveservices.speech\n")
    with pytest.raises(ValueError, match="forbidden import azure"):
        check_edges(tmp_path, [path], quality["imports"], grants if name == "azure.py" else None)


def test_sdk_terms_are_accepted_for_this_package_only() -> None:
    packages = load(POLICY)["packages"]
    validate_terms(SDK, packages[SDK])
    notices = packages[SDK]["notices"]
    text = next(key for key in notices if key.endswith("/LICENSE.md"))
    for name, entry in (
        ("numpy", packages["numpy"] | {"license": TERMS, "metadata_spdx": ""}),
        (SDK, packages[SDK] | {"version": "1.54.0"}),
        (SDK, packages[SDK] | {"notices": notices | {text: ["0" * 64]}}),
        (SDK, packages[SDK] | {"license": "LicenseRef-Microsoft-Speech-SDK-1.54.0"}),
        (SDK, packages[SDK] | {"license": "MIT"}),
        (SDK, packages[SDK] | {"license": f"MIT OR {TERMS}"}),
        (SDK, packages[SDK] | {"notices": {}}),
    ):
        with pytest.raises(ValueError, match="unapproved license"):
            validate_terms(name, entry)


@pytest.mark.parametrize(
    "change",
    [{"approval": "policy"}, {"disposition": "hold"}, {"revision": "1.53.1"}, {"license": "MIT"}],
)
def test_sdk_needs_the_owner_decision(change: dict[str, str]) -> None:
    candidates = load("docs/provenance/server.toml")["candidate"]
    inputs = load("pyproject.toml")["project"], load(POLICY)["packages"], load("uv.lock")["package"]
    project, packages, locked = inputs
    dependencies.validate_runtime_provenance(project, candidates, packages, locked)
    record = next(entry for entry in candidates if entry["distribution"] == SDK)
    record.update(change)
    with pytest.raises(ValueError, match=f"runtime provenance for {SDK}"):
        dependencies.validate_runtime_provenance(project, candidates, packages, locked)


def sdk_wheel(lock: dict[str, Any]) -> dict[str, Any]:
    wheel: dict[str, Any] = next(entry for entry in lock["package"] if entry["name"] == SDK)
    return wheel


def other_version(lock: dict[str, Any]) -> None:
    sdk_wheel(lock)["version"] = "1.54.0"


def other_digest(lock: dict[str, Any]) -> None:
    sdk_wheel(lock)["wheels"][0]["hash"] = f"sha256:{'0' * 64}"


def certifi_returns(lock: dict[str, Any]) -> None:
    lock["package"].append(copy.deepcopy(sdk_wheel(lock)) | {"name": "certifi"})


@pytest.mark.parametrize("change", [other_version, other_digest, certifi_returns])
def test_changed_lock_is_refused(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[dict[str, Any]], None]
) -> None:
    files = {name: load(name) for name in ("pyproject.toml", "uv.lock")}
    monkeypatch.setattr(dependencies, "load", files.__getitem__)
    policy = load(POLICY)
    validate_lock(policy)
    change(files["uv.lock"])
    with pytest.raises(ValueError, match="unlisted wheel|inventory differs"):
        validate_lock(policy)


def test_sdk_stays_out_of_the_image() -> None:
    """SV-047 decides about distribution. The image installs no extra."""
    project, locked = load("pyproject.toml")["project"], load("uv.lock")["package"]
    assert project["optional-dependencies"] == {"speech": [f"{SDK}==1.53.2"]}
    _, everything = dependencies.locked_runtime_graph(project, locked)
    _, image = dependencies.locked_runtime_graph(project | {"optional-dependencies": {}}, locked)
    assert everything.keys() - image.keys() == {SDK, "azure-core"}
    dockerfile = (ROOT / "addon/build/Dockerfile").read_text().replace("\\\n", " ")
    syncs = [line for line in dockerfile.splitlines() if "uv sync" in line]
    assert len(syncs) == 2 and not any("extra" in line or "group" in line for line in syncs)
