#!/usr/bin/env bash

set -euo pipefail

# Default to the activated Nix package; validation can pass a freshly built one.
apm="${2:-/run/current-system/sw/bin/apm}"
# Git remains Homebrew-managed; the invoking shell may predate first activation.
export PATH="$PATH:/opt/homebrew/bin"

repository_root="${1:-$PWD}"
manifest="$repository_root/apm.yml"
lockfile="$repository_root/apm.lock.yaml"

[[ -f "$manifest" ]] || {
  echo "apm.yml not found in $repository_root" >&2
  exit 1
}
[[ -f "$lockfile" ]] || {
  echo "apm.lock.yaml not found in $repository_root" >&2
  exit 1
}
[[ -f "$repository_root/skills/jira-cloud-formatting/SKILL.md" ]] || {
  echo "jira-cloud-formatting skill not found in $repository_root/skills" >&2
  exit 1
}
[[ -x "$apm" ]] || {
  echo "APM is not installed; apply the Nix configuration first." >&2
  exit 1
}

# 0.34 can overwrite edited skills on a normal global reinstall.
apm_version="$("$apm" --version)"
if [[ ! "$apm_version" =~ version\ ([0-9]+)\.([0-9]+)\. ]] ||
  (( BASH_REMATCH[1] == 0 && BASH_REMATCH[2] < 35 )); then
  echo "APM 0.35 or newer is required to preserve edited skills; apply the Nix configuration first." >&2
  exit 1
fi

# APM 0.39.4 can rebind a recreated home when recorded files match. This setup
# requires the original directory and installation before touching user state.
receipt_guard="$(dirname "${BASH_SOURCE[0]}")/refresh-receipt-device.py"
python3 -B "$receipt_guard" --check

# Validate the exact portable inputs before changing the machine's manifest,
# receipts or deployed skills. Project roots must install in project scope;
# this entry point is exclusively the machine-wide common skill owner.
staging="$(mktemp -d "$repository_root/.apm-setup.XXXXXX")"
trap 'rm -rf "$staging"' EXIT
mkdir -p "$staging/.apm/skills"
cp -R "$repository_root/skills/." "$staging/.apm/skills/"
cp "$manifest" "$staging/.apm/apm.yml"
cp "$lockfile" "$staging/.apm/apm.lock.yaml"
HOME="$staging" APM_HOME="$staging/.apm" \
  "$apm" install --global --target agent-skills --only apm --trust-bin --frozen

# The global inputs are shared with other projects. Initialize missing inputs,
# but never take over an existing manifest or lock, even after staging passes.
global_apm="$HOME/.apm"
for name in apm.yml apm.lock.yaml; do
  destination="$global_apm/$name"
  if [[ -L "$destination" ]] || { [[ -e "$destination" ]] && ! cmp -s "$staging/.apm/$name" "$destination"; }; then
    printf 'APM: skipped global skill deployment; existing %s differs. Preserving global inputs and skills.\n' "$name"
    exit 0
  fi
done

# A matching manifest and lock do not prove that this repo owns the deployment:
# older setup runs may already have copied them over another project's inputs.
python3 -B "$receipt_guard" --check "$staging" || {
  status=$?
  if [[ "$status" == 3 ]]; then
    printf 'APM: skipped global skill deployment; existing receipts include skills outside this lock. Preserving global inputs and skills.\n'
    exit 0
  fi
  exit "$status"
}

export APM_HOME="$global_apm"
mkdir -p "$APM_HOME"
for name in apm.yml apm.lock.yaml; do
  destination="$APM_HOME/$name"
  if [[ ! -e "$destination" && ! -L "$destination" ]]; then
    cp -n "$staging/.apm/$name" "$destination"
  fi
  if [[ -L "$destination" ]] || ! cmp -s "$staging/.apm/$name" "$destination"; then
    printf 'APM: global %s changed during setup; refusing deployment.\n' "$name" >&2
    exit 1
  fi
done

# Only after both checks pass, recover the same directory on a new mount.
python3 -B "$receipt_guard"
mkdir -p "$APM_HOME/skills"
cp -Rn "$staging/.apm/skills/." "$APM_HOME/skills/"
"$apm" install --global --target agent-skills --only apm --trust-bin --frozen
