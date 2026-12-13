#!/usr/bin/env bash

set -euo pipefail

# First verified release with the macOS app-bundle GC fix (NixOS/nix#16626).
minimum_version=3.24.5

case "${1:-}" in
  check|upgrade) action="$1" ;;
  *) printf 'Usage: %s {check|upgrade}\n' "$0" >&2; exit 2 ;;
esac

read_daemon_version() {
  local output line
  local pattern='^Determinate Nixd daemon version: ([0-9]+\.[0-9]+\.[0-9]+)$'
  output="$(determinate-nixd version)" || return 1
  while IFS= read -r line; do
    if [[ "$line" =~ $pattern ]]; then
      printf '%s\n' "${BASH_REMATCH[1]}"
      return 0
    fi
  done <<< "$output"
  return 1
}

version_meets_minimum() {
  local major minor patch min_major min_minor min_patch
  IFS=. read -r major minor patch <<< "$1"
  IFS=. read -r min_major min_minor min_patch <<< "$minimum_version"
  (( 10#$major > 10#$min_major ||
     (10#$major == 10#$min_major && 10#$minor > 10#$min_minor) ||
     (10#$major == 10#$min_major && 10#$minor == 10#$min_minor && 10#$patch >= 10#$min_patch) ))
}

if ! version="$(read_daemon_version)"; then
  printf 'Cannot determine the running Determinate Nix daemon version. Run: determinate-nixd version\n' >&2
  exit 1
fi

if version_meets_minimum "$version"; then
  printf 'Determinate Nix daemon %s meets the minimum (%s).\n' "$version" "$minimum_version"
  exit 0
fi

if [[ "$action" == check ]]; then
  printf 'Determinate Nix daemon %s is below the required %s. Run: make nix-upgrade\n' \
    "$version" "$minimum_version" >&2
  exit 1
fi

sudo /usr/local/bin/determinate-nixd upgrade --version "v$minimum_version"
if ! version="$(read_daemon_version)" || ! version_meets_minimum "$version"; then
  printf 'Upgrade did not confirm a running Determinate Nix daemon at %s or newer.\n' "$minimum_version" >&2
  exit 1
fi
printf 'Determinate Nix daemon %s meets the minimum (%s).\n' "$version" "$minimum_version"
