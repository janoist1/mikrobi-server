"""Portable field declaration and deterministic constants for both endpoint builds."""

import json

from tools.schema.check import Checked
from tools.schema.validator import Object, require


def declaration(lang: str, control: Object, binary: Object, digest: str) -> Object:
    defs = control["$defs"]
    controls: Object = {"D": {}, "S": {}}
    for sender, table in controls.items():
        for ref in defs[sender]["anyOf"]:
            message = defs[ref["$ref"].split("/")[-1]]
            props = message["properties"]
            name = props["type"]["const"]
            fields = {k for k, v in props.items() if v is not False}
            required = set(message["required"])
            require(name not in table and {"type", "v"} <= required <= fields, "control table")
            table[name] = dict(required=sorted(required), optional=sorted(fields - required))
    return dict(lang=lang, digest=digest, binary=binary, controls=controls)


def emit(lang: str, contract: Checked) -> str:
    binary = contract.binary
    values: Object = dict(
        digest=contract.digest,
        version=contract.control["$defs"]["hello"]["properties"]["v"]["const"],
    )
    values.update({k: v for k, v in binary.items() if isinstance(v, int | str)})
    for field in binary["fields"]:
        for key in ("offset", "width", "minimum", "maximum"):
            values[f"{field['field']}_{key}"] = field[key]
    for way, direction in binary["directions"].items():
        for key in ("rate_hz", "first_stream", "parity"):
            values[f"{way}_{key}"] = direction[key]
        for ms, count in direction["samples"].items():
            values[f"{way}_samples_{ms}"] = count
    cpp = lang == "cpp"
    lines = ["#pragma once", "namespace mikrobi::v1 {"] if cpp else []
    for key, value in values.items():
        name = "k" + "".join(part.capitalize() for part in key.split("_")) if cpp else key.upper()
        line = f"{name} = {json.dumps(value)}"
        lines.append(f"inline constexpr auto {line};" if cpp else line)
    if cpp:
        lines.append("}  // namespace mikrobi::v1")
    return "\n".join(lines)
