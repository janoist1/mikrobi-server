#!/usr/bin/env bash
# Build the ARM64 base image, then check its config, its contents and its stop behavior.
# Only the build uses the network. Nothing is pushed. After the build, every step uses the
# image and container IDs created here, so a parallel run cannot be affected.
set -euo pipefail
cd "$(dirname "$0")/../.."

platform=linux/arm64
sandbox=(--platform "$platform" --network none --read-only --cap-drop ALL
    --security-opt no-new-privileges)
scratch=$(mktemp -d)
container=
cleanup() {
    rm -rf "$scratch"
    if [[ -n "$container" ]]; then
        docker rm --force "$container" >/dev/null
    fi
}
trap cleanup EXIT

python3.12 -E -s -m addon.build.context | DOCKER_BUILDKIT=1 docker build --platform "$platform" \
    --file addon/build/Dockerfile --iidfile "$scratch/image" --tag mikrobi-w0-runtime:local -
image=$(<"$scratch/image")

config=$(docker image inspect "$image" --format \
    '{{.Os}}/{{.Architecture}} user={{.Config.User}} ports={{json .Config.ExposedPorts}} volumes={{json .Config.Volumes}}')
expected="$platform user=10001:10001 ports=null volumes=null"
if [[ "$config" != "$expected" ]]; then
    printf 'FAIL image config: %s\n' "$config" >&2
    exit 1
fi
printf 'PASS image config: %s\n' "$config"
printf 'Image size: %s bytes\n' "$(docker image inspect "$image" --format '{{.Size}}')"

docker run --rm "${sandbox[@]}" \
    --mount "type=bind,src=$PWD/addon/build/smoke.py,dst=/smoke.py,readonly" \
    --mount "type=bind,src=$PWD/docs/quality/dependencies.toml,dst=/dependencies.toml,readonly" \
    "$image" python -I /smoke.py

# The default command as PID 1, where signals without a handler are ignored.
container=$(docker create "${sandbox[@]}" "$image")
docker start "$container" >/dev/null
ready=no
for _ in {1..50}; do
    if [[ "$(docker logs "$container" 2>&1)" == *'"state": "ready"'* ]]; then
        ready=yes
        break
    fi
    sleep 0.2
done
docker stop -t 10 "$container" >/dev/null
status=$(docker inspect "$container" --format '{{.State.ExitCode}}')
if [[ "$ready" != yes || "$status" != 0 ]]; then
    printf 'FAIL docker stop: ready=%s exit %s\n' "$ready" "$status" >&2
    exit 1
fi
printf 'PASS docker stop: exit 0 as PID 1\n'
