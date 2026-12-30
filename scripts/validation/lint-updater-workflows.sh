#!/usr/bin/env bash

set -euo pipefail

version=$(jq -er '.actionlint.version | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+$"))' release-pins.json)
checksum=$(jq -er '.actionlint.hash | ltrimstr("sha256-")' release-pins.json \
  | base64 -d | od -An -v -tx1 | tr -d '[:space:]')
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
archive="$work/actionlint.tar.gz"
curl --fail --silent --show-error --location --max-time 30 --retry 2 \
  "https://github.com/rhysd/actionlint/releases/download/v$version/actionlint_${version}_linux_amd64.tar.gz" \
  --output "$archive"
printf '%s  %s\n' "$checksum" "$archive" | sha256sum --check
tar -xzf "$archive" -C "$work" actionlint
"$work/actionlint" .github/workflows/update-*.yml
