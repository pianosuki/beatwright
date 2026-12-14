#!/usr/bin/env bash
# Run from the Beatwright checkout. Only the image build and dependency
# download need the network. The container mounts the release files and the
# interpreter read-only.
set -euo pipefail
cd "$(dirname "$0")/.."
assets=$(realpath "${1:-dist}")
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
python=$(uv python find --no-project --managed-python --system "$(cat .python-version)")
prefix=$("$python" -I -c 'import sys; print(sys.base_prefix)')
"$python" -Im pip --isolated --disable-pip-version-check download --dest "$scratch/deps" \
    --no-deps --only-binary=:all: --require-hashes -r "$assets/dependencies.txt"
docker build --iidfile "$scratch/image" - < tools/almalinux.dockerfile
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
    --user 1000:1000 --tmpfs /tmp:rw,exec,nosuid,size=1g --workdir /tmp --env HOME=/tmp \
    -v "$prefix:/opt/python:ro" -v "$scratch/deps:/deps:ro" -v "$assets:/candidate:ro" \
    -v "$PWD/tools/check_glibc.py:/check.py:ro" \
    "$(cat "$scratch/image")" /opt/python/bin/python3.15 -IB /check.py
