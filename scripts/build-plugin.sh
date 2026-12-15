#!/bin/sh
# Zip the alex plugin and its skill for upload on claude.ai. Output: dist/alex.zip and dist/work-assistant.zip
set -eu
cd "$(dirname "$0")/.."
command -v zip >/dev/null || { echo "install zip first (sudo apt install zip)" >&2; exit 1; }
mkdir -p dist
rm -f dist/alex.zip dist/work-assistant.zip
(cd plugin/alex && zip -qr ../../dist/alex.zip .claude-plugin skills)
(cd plugin/alex/skills && zip -qr ../../../dist/work-assistant.zip work-assistant)
ls -l dist/
