"""Closed Draft 2020-12 subset for the v1 fixtures, plus ENV wire restrictions."""

import json
import math
import re
from typing import Any

type Object = dict[str, Any]
DRAFT = "https://json-schema.org/draft/2020-12/schema"
TYPES = {"integer": int, "boolean": bool, "object": dict, "array": list, "string": str}


class ContractError(ValueError):
    """Only fixed diagnostic strings may cross the command line boundary."""


def require(condition: object, reason: str) -> None:
    if not condition:
        raise ContractError(reason)


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _members(pairs: list[tuple[str, Any]]) -> Object:
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate member")
    return result


def _number(value: str) -> float:
    number = float(value)
    require(math.isfinite(number), "nonfinite number")
    return number


def _integer(value: str) -> int | float:
    number = _number(value)
    return number if value == "-0" else int(value)


def document(raw: bytes) -> Object:
    value = json.loads(
        raw.decode(),
        object_pairs_hook=_members,
        parse_int=_integer,
        parse_float=_number,
        parse_constant=_number,
    )
    if not isinstance(value, dict):
        raise ValueError("object required")
    return value


def _bounds(value: object, depth: int) -> None:
    if isinstance(value, str):
        require(len(value.encode()) <= 2048, "string size")
    if isinstance(value, list | dict):
        require(depth <= 8, "depth")
        if isinstance(value, list):
            require(len(value) <= 64, "array size")
        else:
            for item in value.values():
                _bounds(item, depth + 1)
        for item in value:
            _bounds(item, depth + 1)


def parse(raw: bytes) -> Object:
    """Perform byte and lexical checks before validating declared members."""
    require(len(raw) <= 8192, "text size")
    value = document(raw)
    _bounds(value, 1)
    return value


def _names(value: Any) -> bool:
    return (
        isinstance(value, list)
        and all(isinstance(x, str) for x in value)
        and len(set(value)) == len(value)
    )


def _literal(keyword: str, value: Any) -> bool:
    match keyword:
        case "type":
            return isinstance(value, str) and value in TYPES
        case "const":
            return type(value) in (str, int, bool)
        case "enum":
            return (
                isinstance(value, list)
                and bool(value)
                and all(_literal("const", item) for item in value)
                and len(set(map(canonical, value))) == len(value)
            )
        case "minimum" | "maximum":
            return type(value) is int
        case "minItems" | "maxItems" | "minLength" | "maxLength" | "multipleOf":
            return type(value) is int and value >= (1 if keyword == "multipleOf" else 0)
        case "uniqueItems" | "additionalProperties":
            return type(value) is bool
        case "required":
            return _names(value)
        case "dependentRequired":
            return isinstance(value, dict) and all(_names(x) for x in value.values())
        case "pattern":
            try:
                return isinstance(value, str) and bool(re.compile(value))
            except re.error:
                return False
        case _:
            return False


class Schema:
    """Reject unsupported keywords even under unused definitions. Only local acyclic refs."""

    def __init__(self, root: Object):
        require(root.get("$schema") == DRAFT, "schema dialect")
        self.root = root
        self.defs = root.get("$defs", {})
        require(isinstance(self.defs, dict), "definitions")
        self._check(root, set())

    def _check(self, rule: Any, stack: set[str]) -> None:
        if isinstance(rule, bool):
            return
        require(isinstance(rule, dict), "subschema")
        for key, value in rule.items():
            match key:
                case "$schema" if rule is self.root:
                    continue
                case "$ref":
                    require(isinstance(value, str) and value.startswith("#/$defs/"), "local ref")
                    name = value[8:]
                    require(name in self.defs and name not in stack, "invalid reference")
                    self._check(self.defs[name], stack | {name})
                case "properties" | "$defs":
                    require(key == "properties" or rule is self.root, "nested definitions")
                    require(isinstance(value, dict), "schema mapping")
                    for child in value.values():
                        self._check(child, stack)
                case "allOf" | "anyOf":
                    require(isinstance(value, list) and value, "schema alternatives")
                    for child in value:
                        self._check(child, stack)
                case "items" | "contains" | "not":
                    self._check(value, stack)
                case _:
                    require(_literal(key, value), "unknown or malformed keyword")

    def matches(self, value: Any, sender: str | None = None) -> bool:
        return self._match(self.root if sender is None else self.defs[sender], value)

    def _match(self, rule: Any, value: Any) -> bool:
        if isinstance(rule, bool):
            return rule
        if "$ref" in rule and not self._match(self.defs[rule["$ref"][8:]], value):
            return False
        if "type" in rule and type(value) is not TYPES[rule["type"]]:
            return False
        if "const" in rule and canonical(value) != canonical(rule["const"]):
            return False
        if "enum" in rule and canonical(value) not in map(canonical, rule["enum"]):
            return False
        if "not" in rule and self._match(rule["not"], value):
            return False
        if "anyOf" in rule and not any(self._match(r, value) for r in rule["anyOf"]):
            return False
        if not all(self._match(r, value) for r in rule.get("allOf", [])):
            return False
        if isinstance(value, dict):
            return self._object(rule, value)
        if isinstance(value, list):
            return self._array(rule, value)
        if isinstance(value, str):
            return rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", len(value)) and (
                "pattern" not in rule or re.search(rule["pattern"], value) is not None
            )
        if type(value) in (int, float):
            return rule.get("minimum", value) <= value <= rule.get("maximum", value) and (
                "multipleOf" not in rule or value % rule["multipleOf"] == 0
            )
        return True

    def _object(self, rule: Object, value: Object) -> bool:
        if not value.keys() >= set(rule.get("required", [])):
            return False
        for key, names in rule.get("dependentRequired", {}).items():
            if key in value and not value.keys() >= set(names):
                return False
        props = rule.get("properties", {})
        extra = rule.get("additionalProperties", True)
        return all(self._match(props.get(k, extra), v) for k, v in value.items())

    def _array(self, rule: Object, value: list[Any]) -> bool:
        if not rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", len(value)):
            return False
        if rule.get("uniqueItems") and len(set(map(canonical, value))) != len(value):
            return False
        if "contains" in rule and not any(self._match(rule["contains"], x) for x in value):
            return False
        return all(self._match(rule.get("items", True), x) for x in value)
