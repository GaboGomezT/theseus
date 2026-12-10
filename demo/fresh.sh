#!/usr/bin/env bash
# A clean demo folder: only the warehouse inputs, no .theseus record, no generated code.
# Usage: demo/fresh.sh [folder]   (default: ~/dev/theseus-demo)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
target="${1:-$HOME/dev/theseus-demo}"
rm -rf "$target"
mkdir -p "$target"
cp "$here/warehouse/warehouse_north.csv" "$here/warehouse/warehouse_south.json" "$here/warehouse/DATA_NOTES.md" "$target/"
echo "Ready: $target"
ls -A "$target"
