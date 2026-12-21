"""HTTPS fixture oracle. Only synthetic admission outcomes enter this model."""

import re

from tools.schema.validator import Object


def allowed(request: Object, name: str, resource: str, now: int) -> bool:
    """Require the current principal, resource and purpose. Expiry is exclusive."""
    if name == "demo_session":
        return request.get("challenge") is True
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
    """Match exact origin and route first. Only admitted captures consume a grant."""
    path, query, _ = request["path"].partition("?")
    target = endpoint(routes, request["method"], path)
    if not target or request["origin"] == "other":
        return 404
    name, resource = target
    route = routes[name]
    if query or request.get("range"):
        return 400
    if request["profile"] != request["origin"] or request["profile"] not in route["sender"]:
        return 403
    if request.get("auth"):
        return 401
    if not allowed(request, name, resource, now):
        return 403
    if request["content_type"] != route["content_type"]:
        return 415
    if (
        request["bytes"] > route["bound_bytes"]
        or request["response_bytes"] > route["response_bytes"]
    ):
        return 413
    if request["elapsed_ms"] > route["timeout_ms"]:
        return "timeout"
    condition = request.get("condition")
    if condition in ("bad_digest", "size_mismatch", "wrong_target"):
        return "reject"
    failures = {"conflict": 409, "version": 426, "quota": 429, "full": 503}
    if condition in failures:
        return failures[condition]
    if name == "vision":
        request["grant"]["used"] = True
    if name == "demo_session" or condition == "empty":
        return 204
    return 202 if condition == "queued" else 200
