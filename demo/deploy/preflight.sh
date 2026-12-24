#!/usr/bin/env bash
set -eu
failed=0
for command in uv openssl podman python3 curl rsync node npm; do
    command -v "$command" >/dev/null || { echo "missing $command"; failed=1; }
done
if test "$(id -u)" = 0; then echo 'use an unprivileged user with rootless Podman'; failed=1; fi
if command -v podman >/dev/null; then
    podman info --format json | python3 -c 'import sys,json; h=json.load(sys.stdin)["host"]; assert h["security"]["rootless"] and h["cgroupVersion"]=="v2" and h["security"]["seccompEnabled"]' || failed=1
fi
df -h .
free -h
if test -f /.dockerenv; then echo 'container host: verify nested Podman and cgroups'; fi
exit "$failed"
