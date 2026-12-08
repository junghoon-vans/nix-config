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

# Only after portable inputs validate, recover the same directory on a new mount.
python3 -B "$receipt_guard"

# Use the common source and receipt directory for all legacy uninstalls.
export APM_HOME="$HOME/.apm"

# APM can update a ref in place, but will not overwrite another provider's files.
# Retire only the superseded declarations using their old lock and local receipts.
legacy_pstack=()
for package in \
  heydamir/unslop/skills/unslop \
  mattpocock/skills/skills/engineering/tdd \
  backnotprop/pstack/skills/principle-boundary-discipline \
  backnotprop/pstack/skills/principle-encode-lessons-in-structure \
  backnotprop/pstack/skills/principle-fix-root-causes \
  backnotprop/pstack/skills/principle-foundational-thinking \
  backnotprop/pstack/skills/principle-make-operations-idempotent \
  backnotprop/pstack/skills/principle-migrate-callers-then-delete-legacy-apis \
  backnotprop/pstack/skills/principle-minimize-reader-load \
  backnotprop/pstack/skills/principle-model-the-domain \
  backnotprop/pstack/skills/principle-sequence-verifiable-units \
  backnotprop/pstack/skills/principle-subtract-before-you-add \
  backnotprop/pstack/skills/principle-test-behavior-not-implementation; do
  if [[ -d "$HOME/.apm/apm_modules/$package" ]]; then
    legacy_pstack+=("$package")
  fi
done
if [[ -n "${legacy_pstack[*]:-}" ]]; then
  # APM uninstall may remove unchanged siblings before refusing an edited file.
  # Verify the old deployment first, before it has a chance to remove anything.
  python3 -B "$(dirname "${BASH_SOURCE[0]}")/check-legacy-skill-files.py" "${legacy_pstack[@]}"
  "$apm" uninstall --global "${legacy_pstack[@]}"
fi

# Retire the legacy external skill while APM still has its old ownership ledger.
if [[ -d "$HOME/.apm/apm_modules/netresearch/jira-skill/skills/jira-syntax" ]]; then
  "$apm" uninstall --global netresearch/jira-skill/skills/jira-syntax
fi

mkdir -p "$HOME/.apm/skills"
cp -R "$staging/.apm/skills/." "$HOME/.apm/skills/"
cp "$staging/.apm/apm.yml" "$HOME/.apm/apm.yml"
cp "$staging/.apm/apm.lock.yaml" "$HOME/.apm/apm.lock.yaml"
"$apm" install --global --target agent-skills --only apm --trust-bin --frozen
