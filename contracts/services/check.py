"""PR-016 data checks. Stateful outcomes are exercised by tests/pr_016."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from tools.schema.validator import Object, Schema, canonical, document, parse, require

CONTROLS = {"call", "result", "capabilities", "notify", "job", "job_ack"}


def read(path: Path) -> Object:
    return document(path.read_bytes())


def pin(root: Path, voice: str) -> Object:
    files = {
        path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in [root / "lifecycle.md", *root.rglob("*.json")]
        if path != root / "lock.json"
    }
    revisions = dict(service_revision="services-v1.0-rc3", voice_digest=voice)
    payload = canonical({**revisions, "files": files})
    return {**revisions, "digest": sha256(payload.encode()).hexdigest()}


class ServiceSchemas:
    def __init__(self, root: Path, control: Object):
        self.catalog = read(root / "catalog.json")
        self.voice = Schema(control)
        self.service = Schema(read(root / "service.schema.json"))

    def matches(self, name: str, sender: str, value: Object) -> bool:
        meta = self.catalog[name]
        raw = canonical(value).encode()
        if sender not in meta["sender"] or len(raw) > meta["bound_bytes"]:
            return False
        if name in CONTROLS:
            if value.get("type") != name or not self.voice.matches(parse(raw), sender):
                return False
            if name != "result":
                return True
        return self.service.matches(value, name)

    def trace(self, case: Object, kind: str) -> None:
        require(self.matches("scope", "resolver", case["owner"]) and case["steps"], "trace owner")
        for step in case["steps"]:
            require(self.matches(kind, "harness", step), "trace event")
            action = step["action"]
            if action in CONTROLS or action == "finish":
                if action != "finish":
                    require(self.matches("scope", "resolver", step["actor"]), "trace scope")
                if kind == "job_step":
                    sender = step["sender"]
                else:
                    sender = "S" if action == "call" else "D"
                name = "result" if action == "finish" else action
                require(self.matches(name, sender, step["message"]), "trace message")


def expand(http: Object, case: Object) -> Object:
    request = deepcopy(http["requests"][case["base"]] | case["change"])
    return {key: value for key, value in request.items() if value is not None}


def check_services(root: Path, voice: str, control: Object) -> None:
    require(read(root / "lock.json") == pin(root, voice), "service digest")
    schemas = ServiceSchemas(root, control)
    routes = read(root / "routes.json")
    for entry in [*schemas.catalog.values(), *routes.values()]:
        require(
            entry["sender"]
            and entry["response"]
            and entry["bound_bytes"] >= 0
            and entry["timeout_ms"] > 0,
            "service metadata",
        )
    seen: set[str] = set()
    for group in ("shapes", "effects", "jobs", "http"):
        vectors = read(root / "vectors" / f"{group}.json")
        require(vectors["cases"], "empty service vectors")
        for case in vectors["cases"]:
            require(case["id"] not in seen, "duplicate service vector")
            seen.add(case["id"])
            if group == "shapes":
                valid = schemas.matches(case["schema"], case["sender"], case["value"])
                require(valid is case["valid"], "service shape")
            elif group == "http":
                require(
                    case["base"] in routes and schemas.matches("http", "D", expand(vectors, case)),
                    "service request",
                )
            else:
                schemas.trace(case, "effect_step" if group == "effects" else "job_step")
