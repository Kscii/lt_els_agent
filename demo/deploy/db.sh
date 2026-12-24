#!/usr/bin/env bash
set -euo pipefail
umask 077
state=${ELS_STATE:-$PWD/.runtime}
mkdir -p "$state"
if ! test -s "$state/root.key"; then printf "Ea1%s" "$(openssl rand -hex 10)" > "$state/root.key"; fi
port=$("$PWD/.venv/bin/python" -c 'from agent.settings import SITE; print(SITE.tdengine.port)')
name=lt-els-td-v1
if [[ $port != 26041 ]]; then name="$name-$port"; fi
image=docker.io/tdengine/tsdb@sha256:0ff9f3a2a004f1627396c82c5e3fd16ce2aebeed75564d24ac372b95c19beae5
podman image exists "$image" || podman pull "$image"
if podman container exists "$name"; then
    test "$(podman inspect --format '{{.Image}}' "$name")" = "$(podman image inspect --format '{{.Id}}' "$image")"
    podman inspect "$name" --format '{{range .Mounts}}{{.Name}} {{.Destination}}{{println}}{{end}}' | grep -qx "$name-data /var/lib/taos"
    if [[ $(podman inspect "$name" --format '{{range .Mounts}}{{if eq .Destination "/run/td-root"}}{{.Source}}{{end}}{{end}}') != "$(realpath "$state/root.key")" ]]; then
        echo "TDengine 已属于另一份演示目录，请复用原 ELS_STATE 或在 config/$ELS_PROFILE.yaml 修改端口" >&2
        exit 1
    fi
    podman start "$name"
else
    podman run -d --name "$name" --hostname "$name" -p "127.0.0.1:$port:6041" --memory 4g -e TAOS_DISABLE_KEEPER=1 -e TAOS_DISABLE_EXPLORER=1 -e TAOS_ROOT_PASSWORD_FILE=/run/td-root -v "$state/root.key:/run/td-root:ro,Z" --cpus 3 --http-proxy=false -e TZ=Asia/Shanghai -e TAOS_FQDN="$name" -e TAOS_NUM_OF_CORES=3 -v "$name-data:/var/lib/taos" "$image"
fi
test "$(podman port "$name" 6041/tcp)" = "127.0.0.1:$port"
