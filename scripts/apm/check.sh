#!/usr/bin/env bash

set -euo pipefail

apm="${1:?usage: check.sh /absolute/path/to/apm}"
repository_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
sandbox="$(mktemp -d "$repository_root/.apm-check.XXXXXX")"
trap 'rm -rf "$sandbox"' EXIT
omp="$(nix build --no-link --no-write-lock-file --print-out-paths \
  '.#darwinConfigurations.junghoonui-MacBookPro.config.workstation.omp.package')/bin/omp"

# Exercise deploy and skill resolution without touching the real user home.
python3 -B "$repository_root/scripts/apm/check.py" "$repository_root" "$sandbox" "$apm" "$omp"
