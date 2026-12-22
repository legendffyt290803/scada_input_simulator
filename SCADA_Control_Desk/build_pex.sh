#!/bin/sh
# Build dist/scada.pex: scada.py, its dependencies and .env in one file.
# Run: ./build_pex.sh   then on site: python3 scada.pex
set -e
cd "$(dirname "$0")"
if [ ! -f .env ]; then
    echo "No .env: copy .env.example to .env and fill it in" >&2
    exit 1
fi
PEX="${PEX:-pex}"
build="$(mktemp -d)"
trap 'rm -rf "$build"' EXIT
cp scada.py .env "$build/"
mkdir -p dist
"$PEX" -r requirements.txt -D "$build" -m scada:main -o dist/scada.pex
echo "Built dist/scada.pex"
