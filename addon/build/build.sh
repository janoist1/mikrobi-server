#!/usr/bin/env bash
# Build the ARM64 base image, then check its config, its contents and its stop behavior.
# Only the build uses the network. Nothing is pushed.
set -euo pipefail
cd "$(dirname "$0")/../.."

image=mikrobi-w0-runtime:local
platform=linux/arm64
sandbox=(--rm --platform "$platform" --network none --read-only --cap-drop ALL
    --security-opt no-new-privileges)

DOCKER_BUILDKIT=1 docker build --platform "$platform" --file addon/build/Dockerfile \
    --tag "$image" .

config=$(docker image inspect "$image" --format \
    '{{.Os}}/{{.Architecture}} user={{.Config.User}} ports={{json .Config.ExposedPorts}} volumes={{json .Config.Volumes}}')
expected="$platform user=10001:10001 ports=null volumes=null"
if [[ "$config" != "$expected" ]]; then
    printf 'FAIL image config: %s\n' "$config" >&2
    exit 1
fi
printf 'PASS image config: %s\n' "$config"
printf 'Image size: %s bytes\n' "$(docker image inspect "$image" --format '{{.Size}}')"

docker run "${sandbox[@]}" --name mikrobi-w0-smoke \
    --mount "type=bind,src=$PWD/addon/build/smoke.py,dst=/smoke.py,readonly" \
    "$image" python -I /smoke.py

# The default command as PID 1, where signals without a handler are ignored.
trap 'docker rm --force mikrobi-w0-pid1 >/dev/null 2>&1 || true' EXIT
docker run "${sandbox[@]}" --name mikrobi-w0-pid1 "$image" &
runner=$!
ready=no
for _ in {1..50}; do
    if docker logs mikrobi-w0-pid1 2>/dev/null | grep -q '"state": "ready"'; then
        ready=yes
        break
    fi
    sleep 0.2
done
docker stop --time 10 mikrobi-w0-pid1 >/dev/null
status=0
wait "$runner" || status=$?
if [[ "$ready" != yes || "$status" -ne 0 ]]; then
    printf 'FAIL docker stop: ready=%s exit %s\n' "$ready" "$status" >&2
    exit 1
fi
printf 'PASS docker stop: exit 0 as PID 1\n'
