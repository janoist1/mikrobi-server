# The server as a Home Assistant add-on

[`addon/supervisor/`](../../addon/supervisor/config.yaml) runs the server of `tools/talk/home.sh` all day beside whatever else is on the host. It has its own slug `mikrobi_v1`, its own data and its own port. **It has never run under a real Supervisor.** Installing, starting and anything on the host needs the owner's explicit yes.

| | Trial on the Mac | Add-on |
|---|---|---|
| Limit of spend | One run: 1 EUR, 10 turns, 15 minutes | One day, 2 EUR and 300 turns unless changed, kept across restarts |
| At the limit | The run ends | The robot says so in Hungarian and rests until midnight |
| Start | A typed yes at each run | `providers: live` in the options |
| Provider keys | Environment of the shell | Masked options. Only in the memory of the server, never in a file of its own |
| Model gateway | May be plain HTTP and without usage reports on 127.0.0.1 | HTTPS, or plain HTTP to another add-on. Has to report its usage |
| Robot's token | Holds a day | Holds while the server runs |
| Files | One private folder | The owner's in `/config`, all others in `/data/mikrobi` |

## Ports and rights

- **8770** is the robot's TLS port, the same number on the host and in `server.toml`, because the robot names it in each request. Do not change it in the add-on's network settings.
- **8099** is the [owner's page](#the-owners-page) and the health. It is not published, and only the Supervisor's fixed address gets an answer.
- No host network, no privileges, no access to the Supervisor or Home Assistant. The process reads options and files as root, gives root up for good and then serves.

## Build the folder

The Supervisor builds the image on the host. No registry is involved.

    python3.12 -m addon.supervisor.bundle --speech > mikrobi_v1.tar

`--speech` adds the Azure Speech SDK. Its terms allow it on our own server but in no image that is given to anybody, so CI builds without it. Without it only `providers: doubles` works. The SQLite of the base image is on hold for distribution too. So never publish either image before SV-047.

## Files and options

The add-on's configuration folder needs `server.toml`, `ca.crt`, `server.crt` and `server.key`, as [folder.py](../../tools/talk/folder.py) describes them. `address` is the host's fixed address in the home network, `port` is 8770. The firmware has to be built with the same `server.toml` and `ca.crt`. Optional: `persona.txt`, and `home.toml` of [home-assistant.md](home-assistant.md). Its token goes into the option `home_token`, not into a file. From the add-on, Home Assistant is `http://homeassistant:8123`.

They are read at each start, so a change needs a restart. What is wrong is told in the log in English, without the value: `Not started. Missing in server.toml: bearer`.

## The owner's page

**Mikrobi** in the side bar of Home Assistant. It is plain HTML without scripts and works on a phone. Its words are Hungarian and all in [texts.py](../../addon/supervisor/texts.py).

- **Állapot**: each robot with its state, version, volume and battery, the spend of the day, faults since the start, and which settings are filled in. Any user of Home Assistant who gets to the ingress can see this.
- **Beszélgetések**: what was said, by robot and day, with a search. One turn, one day or everything can be deleted.
- **Amire emlékszik**: the facts and the notes on days. Each can be corrected or deleted.
- **Hallás**: how a robot listens. Each value shows what is in force, what the image has and what is possible, with a sentence on higher and lower. **Mentés** sets one, **Gyári értékek** all of them.

A new value counts from the end of the present reply, also in a conversation that goes on, and only until the robot restarts. Neither the robot nor the server stores it, so note a value that works. At most 64 changes fit in 15 minutes, the volume included. After that the page says so, and a restart of the robot brings the factory values back at once. Change one at a time and by two or three steps. The page does not show how loud the last question was, because the robot does not report it.

The last three are closed for everybody until an administrator writes the ID of a user into `page_users`. The page shows a user's own ID when it refuses, so: open **Beszélgetések**, copy the ID, save it in the options, restart the add-on. Home Assistant hides the panel from others, but it lets any signed-in user open an ingress and does not tell the add-on who is an administrator.

A deletion is final, except in a backup.

## The day limit

[spend.py](../../addon/supervisor/spend.py) has the rules. Each cost is charged before the provider is asked, at list prices without VAT. The model is asked only while there is money for a whole tale, so the limit cuts none off. What needs no model, such as the volume, a goodbye, a repetition or a yes to a device, goes on until about 0.09 EUR is left, because listening and speaking cost too. The number of turns counts all of them, but not a question that is refused while the model rests. The figure on the page is an upper bound: synthesis is charged twice, because a segment may be sent twice, and a cancelled question costs its whole reserve of 0.08 EUR, or 0.11 for a tale.

It is not a bound if the model costs more than 5 EUR in and 25 EUR out per million tokens, or if the gateway ignores `max_tokens`. It also does not know what others spend with the same keys. **Set a budget at Azure and at the gateway as well.**

If `spend.json` cannot be read, the day counts as used up. If it cannot be written, no turn starts and the robot asks for an adult.

If the model does not answer three questions in a row, for example because of a wrong key, the robot says that it cannot reach its helper, and asks the model nothing for five minutes. What needs no model still works. The page and the event `model_rests` in the log show it. A request that the gateway refuses with 400, 401, 403, 404 or 429 costs nothing.

After a crash or a power cut the next start charges one turn, 0.20 EUR, because the last charges before it may not be in the file.

## From the trial to every day

For the first trial the add-on starts by hand only (`boot: manual`) and nobody restarts it. Once the owner uses it daily, switch on both on its page in Home Assistant, as a step of its own:

- [ ] **Start on boot**, or the robot stays without a server after each restart of the host.
- [ ] **Watchdog**, or a server that hangs or ends stays that way.

Then set `boot: auto` in `config.yaml` too, so that a new installation starts by itself.

## Backup

A backup stops the add-on while it runs, so the database is whole. It contains what the family said, the options with the keys, and `server.key`. Encrypt it and treat it as private.

## Still missing for a daily run

1. **A model gateway.** One of two kinds, and it has to report its usage.
   - Another add-on on the same host: `http://<repository>-<slug>:<port>/v1`, for example `http://local-gateway:4000/v1`, with `-` for each `_`. Question and key then stay on the Supervisor's network of containers (172.30.33.0/24), where other add-ons run too. A name that leads anywhere else gets no connection, and neither does an address, the home network, or an add-on on the host's own network.
   - Any other: HTTPS with a certificate that a public authority issued.
2. **Tunnel.** The robot trusts only its own `ca.crt` and connects to a numeric address. So this works in the home network, not behind a tunnel that shows a certificate of its own. SV-050 owns that.
3. **Certificate.** Nobody warns before `server.crt` ends. From that day the robot does not connect, and a restarted add-on does not start. A new certificate from the same `ca.crt` needs no new firmware.
4. **More than one robot.** One T25S, household `h1`.
5. **Alarm.** The Supervisor restarts a server that hangs only if its watchdog is switched on for the add-on. Nobody is told.
6. **Restore.** A restore onto another host was never tried.
