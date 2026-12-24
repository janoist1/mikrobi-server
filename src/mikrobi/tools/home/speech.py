"""What the robot says about a device.

Which sentence it is. The sentences are in language/hu/home.py. Both have parts ported from
main/xiaozhi-server/plugins_func/functions/home_control_core.py of xiaozhi-esp32-server at
d1aba69bfca30668470611f6495ef3b90a7ada32 (provenance record home-control-formatting).
Modified for Mikrobi: types, a question for each step, and "up/down" beside "on/off".
That source is under these terms:

MIT License

Copyright (c) 2025 xinnan-tech

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from mikrobi.identity.principals import Redacted
from mikrobi.language import pack
from mikrobi.tools.home.devices import Device, Kind


@dataclass(frozen=True, slots=True, repr=False)
class State(Redacted):
    """What Home Assistant says about one entity."""

    value: str
    attributes: Mapping[str, object]
    reported: str = ""
    """When it was last told, as an ISO time."""

    @property
    def known(self) -> bool:
        return self.value not in ("", "unknown", "unavailable")

    @property
    def on(self) -> bool:
        return self.value != "off"

    def number(self, name: str) -> float | None:
        return _number(self.attributes.get(name))


@dataclass(frozen=True, slots=True, repr=False)
class Step(Redacted):
    """One absolute change, so that a second one of the same kind would change nothing.

    `level` is a percentage or a temperature. Without it `on` tells the power.
    """

    device: Device
    on: bool = True
    level: float | None = None

    @property
    def service(self) -> tuple[str, dict[str, object]]:
        if self.level is None:
            return ("turn_on" if self.on else "turn_off"), {}
        if self.device.kind is Kind.LIGHT:
            return "turn_on", {"brightness_pct": round(self.level)}
        return "set_temperature", {"temperature": self.level}

    def holds(self, state: State) -> bool:
        if not state.known:
            return False
        if self.level is None:
            return state.on == self.on
        if not state.on:  # A thermostat keeps its target while it is off.
            return False
        now = level(self.device, state)
        return now is not None and abs(now - self.level) <= self.device.kind.tolerance


def level(device: Device, state: State) -> float | None:
    """The brightness of a light that is on, or the target of a thermostat."""
    if device.kind is Kind.CLIMATE:
        return state.number("temperature")
    raw = state.number("brightness") if state.on else None
    return None if raw is None else max(1, round(raw * 100 / 255))


# What is said


def _number(value: object) -> float | None:
    """States are text and attributes are numbers. Not NaN and not infinite."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if abs(number) < 1e9 else None


def done(step: Step) -> str:
    name, light = step.device.name, step.device.kind is Kind.LIGHT
    if step.level is None:
        return pack.home.switched(name, step.on, light=light)
    return pack.home.set_to(name, step.level, light=light)


def question(step: Step) -> str:
    name, light = step.device.name, step.device.kind is Kind.LIGHT
    if step.level is None:
        return pack.home.shall_i_switch(name, step.on, light=light)
    return pack.home.shall_i_set(name, step.level, light=light)


def already(step: Step) -> str:
    """A light that is asked for what it is already: often a "down" that was heard as "up"."""
    name, light = step.device.name, step.device.kind is Kind.LIGHT
    if step.level is None:
        return pack.home.already_switched(name, step.on, light=light)
    return pack.home.already_set(name, step.level, light=light)


def out_of_bounds(device: Device) -> str:
    light = device.kind is Kind.LIGHT
    return pack.home.out_of_bounds(device.name, device.low, device.high, light=light)


def status(device: Device, state: State) -> str:
    if not state.known:
        return pack.home.unreachable(device.name)
    if device.kind is Kind.LIGHT:
        return pack.home.light_state(device.name, state.on, level(device, state))
    if device.kind is Kind.CLIMATE:
        room = state.number("current_temperature")
        action = str(state.attributes.get("hvac_action"))
        return pack.home.thermostat_state(device.name, state.on, level(device, state), room, action)
    reading = _number(state.value)
    if reading is None:
        return pack.home.sensor_text(device.name, state.value[:40])
    unit = str(state.attributes.get("unit_of_measurement"))
    return pack.home.sensor_state(device.name, reading, unit)


def examples(device: Device) -> tuple[str, ...]:
    """Commands for the recognizer, each direction as often as its opposite.

    Whole phrases, because it confuses the short words for a direction that stand alone.
    """
    if device.kind is Kind.LIGHT:
        return pack.home.light_orders(device.name)
    if device.kind is Kind.CLIMATE:
        return pack.home.thermostat_orders(device.name)
    return (device.name,)
