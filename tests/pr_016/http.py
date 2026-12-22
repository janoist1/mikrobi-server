"""HTTPS fixture oracle. Only synthetic admission outcomes enter this model."""

import re
from dataclasses import dataclass

from tools.schema.validator import Object


def allowed(request: Object, name: str, resource: str, now: int) -> bool:
    """Require the current principal, resource and purpose. Expiry is exclusive."""
    if name == "demo_session":
        return request.get("origin_header") == "match" and request.get("challenge") is True
    if name == "artifact" and not request.get("maintenance"):
        return False
    if not resource:
        return True
    grant = request.get("grant")
    owner = dict(household="h1", device="d1", mode=request["profile"])
    purpose = request.get("purpose") if name == "vision" else name
    return bool(
        grant
        and grant["owner"] == owner
        and grant["resource"] == resource
        and grant["purpose"] == purpose
        and grant["generation"] == 1
        and now < grant["expires_ms"]
        and not grant["used"]
    )


def endpoint(routes: Object, method: str, path: str) -> tuple[str, str] | None:
    for name, route in routes.items():
        pattern = re.escape(route["path"]).replace(re.escape("{id}"), "([A-Za-z0-9_-]{1,64})")
        match = re.fullmatch(pattern, path)
        if match and method == route["method"]:
            return name, match[1] if match.groups() else ""
    return None


def decide(routes: Object, request: Object, now: int) -> int | str:
    """Match listener and route first. Only admitted captures consume a grant."""
    path, query, _ = request["path"].partition("?")
    target = endpoint(routes, request["method"], path)
    if not target or request["listener"] not in routes[target[0]]["listeners"]:
        return 404
    name, resource = target
    route = routes[name]
    if query or request.get("range") or request.get("malformed"):
        return 400
    if name != "demo_session" and request.get("auth"):
        return 401
    if request["profile"] != request["listener"] or request["profile"] not in route["sender"]:
        return 403
    if not allowed(request, name, resource, now):
        return 403
    if name != "demo_session" and request.get("bindings", 1) != 1:
        return 409
    if request.get("quota"):
        return 429
    if request.get("full"):
        return 503
    if request["content_type"] != route["content_type"]:
        return 415
    if request.get("declared_bytes", 0) > route["bound_bytes"]:
        return 413
    if name == "vision":
        request["grant"]["used"] = True
    return body(name, route, request)


def body(name: str, route: Object, request: Object) -> int | str:
    if (
        request["bytes"] > route["bound_bytes"]
        or request["response_bytes"] > route["response_bytes"]
    ):
        return 413
    if "stall_ms" in route and request.get("stall_ms", 0) >= route["stall_ms"]:
        return "timeout"
    if request["elapsed_ms"] > route["timeout_ms"]:
        return "timeout"
    if request.get("schema_error"):
        return 400
    condition = request.get("condition")
    if condition == "conflict":
        return 409
    if condition in ("bad_digest", "size_mismatch", "wrong_target"):
        return "reject"
    if name == "demo_session" or condition == "empty":
        return 204
    return 202 if condition == "queued" else 200


@dataclass
class Capture:
    """One D upload per grant, regardless of S's consumption decision."""

    may_upload: bool = True

    def complete(self, outcome: int | str, lost: bool) -> str:
        self.may_upload = False
        if lost or outcome == "timeout":
            return "unknown"
        return "ok" if outcome in (200, 202) else "failed"
