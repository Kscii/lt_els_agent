#!/usr/bin/env bash
set -euo pipefail
umask 077
state=${ELS_STATE:-$PWD/.runtime}
version=3.12
lib="$state/sandbox-lib-$version"
image=$(<"$(dirname "$0")/sandbox.image")
podman image exists "$image" || podman pull "$image"
mkdir -p "$state"
if ! test -e "$lib/pyarrow/__init__.py"; then
    staging=$(mktemp -d "$state/deps-XXXX")
    uv pip install --python "$version" --only-binary :all: --target "$staging" \
        --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
        pandas==3.1.2 numpy==2.5.5 scipy==1.18.1 pyarrow==27.0.0 python-dateutil==4.0.0 tzdata==2026.6
    mv -T "$staging" "$lib"
fi
podman run --pull=never --rm --network=none --read-only --memory=1g --cpus=2 --pids-limit=48 \
  -v "$lib:/libpy:ro,z" -e PYTHONPATH=/libpy -e OPENBLAS_NUM_THREADS=1 "$image" \
  python -B -c '
import sys
from pathlib import Path
assert sys.version.startswith(sys.argv[1] + "."), sys.version
import pandas, pyarrow, scipy
assert int(Path("/sys/fs/cgroup/memory.max").read_text()) <= 1073741824
assert int(Path("/sys/fs/cgroup/pids.max").read_text()) <= 48
print("Sandbox Python", sys.version.split()[0], "libraries and cgroups OK")
' "$version"
