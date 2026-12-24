"""SV-032 interface 1. The devices of a household in Home Assistant, by voice.

    async with open_pool() as pool:                         # client.py, one for the server
        home = Home(devices(raw), RestAssistant(pool, url, token, failed))   # one per household
        hand = Hand(home, store, place, sid)                # one per connection, SV-017's Tools

The weather is apart from this (weather.py, SV-075): it is only read, and the model words it.

Preconditions
    `home` belongs to the household of `place`, and `sid` never repeats. The owner looks both up
    by the admitted scope and never by anything that a device or a model said.
Invariants
    Only a device of the household's own list can be reached, and only a light, a thermostat or a
    sensor. The bounds of its kind hold whatever the list says.
    The model only proposes. A change needs a readable state and heard words that agree with it:
    "fel/le/be/ki" for the power, "feljebb/lejjebb/..." or the number itself for a level. If they
    name exactly one device of the list, it is that one, and a room or a number has to fit
    (heard.py). Otherwise the robot asks back, at most twice in a row. The same if the device is
    already as asked, or a thermostat is off. A plain "igen" in the next question of the
    conversation then does it, if the robot has played our question to its end.
    At most one change per turn. Its id is on the disk as uncertain before the request leaves,
    and nothing ever sends it again, also not after a reconnect or a restart. A store that does not
    take it is told as that, and not as a fault of the home.
Postconditions
    run() returns the Hungarian sentence that is true now. After an uncertain request it reads
    the state first. If that does not show the change, the operation stays uncertain, because
    it may still come.
    A turn that is cancelled during the request leaves it uncertain. The next request for the
    device reads its state first in any case.
"""
