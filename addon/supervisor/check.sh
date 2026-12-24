#!/usr/bin/env bash
# Build the add-on image as the Supervisor would, without the Speech SDK, and run it on a network
# like that of the Supervisor. Synthetic options, files and doubles. Nothing is pushed or kept.
set -euo pipefail
cd "$(dirname "$0")/../.."

platform=linux/arm64
scratch=$(mktemp -d)
image= container= network= volume= config=
cleanup() {
    [[ -z "$container" ]] || docker rm --force "$container" >/dev/null
    [[ -z "$volume" ]] || docker volume rm "$volume" >/dev/null
    [[ -z "$config" ]] || docker volume rm "$config" >/dev/null
    [[ -z "$network" ]] || docker network rm "$network" >/dev/null
    rm -rf "$scratch"
}
trap cleanup EXIT

python3.12 -E -s -m addon.supervisor.bundle | DOCKER_BUILDKIT=1 docker build \
    --platform "$platform" --iidfile "$scratch/image" -
image=$(<"$scratch/image")
printf 'Image size: %s bytes\n' "$(docker image inspect "$image" --format '{{.Size}}')"

# The files of an owner.
mkdir "$scratch/config"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=synthetic \
    -addext subjectAltName=DNS:robot-server.test \
    -keyout "$scratch/config/server.key" -out "$scratch/config/server.crt" 2>/dev/null
cp "$scratch/config/server.crt" "$scratch/config/ca.crt"
cat >"$scratch/config/server.toml" <<'TOML'
host = "robot-server.test"
address = "192.168.7.7"
port = 8770
time_source = "time.invalid"
anchor = "ca.crt"
bearer = "invented-token-of-no-robot"
TOML
chmod -R a+rX "$scratch"

# In the container they belong to root and nobody else can read them.
config=$(docker volume create)
docker run --rm --network none --mount "type=volume,src=$config,dst=/config" \
    --mount "type=bind,src=$scratch/config,dst=/from,readonly" \
    "$image" sh -c 'umask 077 && cp /from/* /config/'

# The options belong to root and nobody else can read them.
volume=$(docker volume create)
docker run --rm --network none --mount "type=volume,src=$volume,dst=/data" "$image" python -c '
import json, os
os.umask(0o077)
with open("/data/options.json", "w") as file:
    json.dump({"providers": "doubles", "daily_limit_eur": 2.0, "daily_turns": 300}, file)
'

# The status page answers to this one address only, so a client can be the Supervisor or not.
network=$(docker network create --internal --subnet 172.30.32.0/23 "mikrobi-check-$$-$RANDOM")
container=$(docker create --platform "$platform" --network "$network" --ip 172.30.33.7 \
    --security-opt no-new-privileges \
    --mount "type=volume,src=$volume,dst=/data" \
    --mount "type=volume,src=$config,dst=/config,readonly" "$image")

probe() { # address of the client, name of the check
    docker run --rm --network "$network" --ip "$1" --cap-drop ALL --read-only \
        --mount "type=bind,src=$PWD/addon/supervisor/smoke.py,dst=/smoke.py,readonly" \
        --mount "type=bind,src=$scratch/config/ca.crt,dst=/ca.crt,readonly" \
        "$image" python -I /smoke.py "$2" 172.30.33.7
}

for start in 1 2; do
    docker start "$container" >/dev/null
    ready=no
    for _ in {1..100}; do
        if [[ "$(docker logs "$container" 2>&1 | grep -c '"event": "ready"')" == "$start" ]]; then
            ready=yes
            break
        fi
        sleep 0.2
    done
    if [[ "$ready" != yes ]]; then
        printf 'FAIL start %s\n' "$start" >&2
        docker logs "$container" >&2
        exit 1
    fi
    probe 172.30.32.2 supervisor
    probe 172.30.33.8 stranger
    docker exec "$container" python -I -c '
from pathlib import Path
status = Path("/proc/1/status").read_text().splitlines()
fields = {line.split(":")[0]: line.split()[1:] for line in status}
assert fields["Uid"] == ["10001"] * 4 and fields["Gid"] == ["10001"] * 4, fields["Uid"]
assert int(fields["CapEff"][0], 16) == 0, fields["CapEff"]
found = Path("/data/mikrobi/memory-doubles/mikrobi.sqlite3")
assert found.stat().st_uid == 10001 and found.stat().st_mode & 0o777 == 0o600
'
    docker stop -t 15 "$container" >/dev/null
    status=$(docker inspect "$container" --format '{{.State.ExitCode}}')
    if [[ "$status" != 0 ]]; then
        printf 'FAIL stop %s: exit %s\n' "$start" "$status" >&2
        exit 1
    fi
    printf 'PASS start and stop %s\n' "$start"
done
printf 'PASS add-on image, Speech SDK excluded\n'
