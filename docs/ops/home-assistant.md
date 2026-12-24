# Allow devices in Home Assistant

Without these two files the robot reaches no device and the model is offered no function. Both belong to the user of the server, have mode 0600 and are no links.

| Start | Folder |
|---|---|
| `python -m addon.v1 --data <folder>` | that folder |
| `tools/talk/home.sh <private folder> --providers live` | the private folder, beside `server.toml`. The household is `h1` |

`home-h1.token` has the long-lived access token of household `h1` and nothing else. Give it a user of its own without administrator rights. `home.toml` has one table for each household with devices. All names here are invented:

```toml
[h1]
url = "http://homeassistant.local:8123"
weather = "weather.example"   # may be left out, or stand alone without devices

[[h1.devices]]
name = "olvasólámpa"          # as people say it, and as the robot says it
kind = "light"                # light, climate or sensor
entity = "light.example_reading"
area = "kuckó"                # area, aliases, min and max may be left out
aliases = ["kislámpa"]
max = 80                      # percent, inside 1 to 100

[[h1.devices]]
name = "fűtés"
kind = "climate"
entity = "climate.example"
min = 18                      # °C, inside 10 to 30
max = 24

[[h1.devices]]
name = "kuckó hőmérséklet"
kind = "sensor"
entity = "sensor.example_temperature"
area = "kuckó"
```

The names, areas and aliases go to the speech recognizer and to the model. The token goes only to `url`, in plain text if that is `http`. So `http` is accepted only for a private or loopback address, a name without a dot, `.local` and `.home.arpa`. Anything else is `URL` and needs `https`.

`weather` names one weather entity. When somebody asks about the weather, the server reads its state and asks `weather.get_forecasts` for the daily forecast, which changes nothing. The model gets the conditions, degrees and chances of rain, but no name or place. If the state is unavailable or was last reported more than 6 hours ago, or if the forecast is missing, the robot says that it does not know. Only degrees Celsius are told.

A name or alias is a promise: who says it means exactly that device. So with several lamps give none of them the alias `lámpa` or `villany`, or "kapcsold fel a lámpát" always means that one. Give each device its `area`. A request with a room ("a konyhában") that does not fit the lamp is asked back.

Both files are read once at the start. A wrong one stops the start with `home_rejected` and a fixed word: `UNSAFE` for the mode or owner, `TOKEN`, `URL`, `TOML`, `FIELDS`, `HOUSEHOLD`, `NAME`, `KIND`, `ENTITY`, `LIMITS`, `AMBIGUOUS` for a name that two devices share, `DEVICES` for none or more than 24, `SIZE` if the names are too long for a request to the model.

While the server runs, `home_failed` reports a request that failed: `CONNECTION`, `UNCERTAIN`, `TOKEN`, `ANSWER` or `HTTP_<status>`.
