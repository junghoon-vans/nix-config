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

# Never use the real user's APM home, manifest, lock or deployment receipts.
# Only the frozen skill payload is published to the shared runtime directory.
managed_root="$HOME/.local/share/nix-config"
destination="$managed_root/skills"
for path in "$managed_root" "$destination"; do
  if [[ -L "$path" ]] || { [[ -e "$path" ]] && [[ ! -d "$path" ]]; }; then
    printf 'APM: refusing linked or non-directory skill destination: %s\n' "$path" >&2
    exit 1
  fi
done

staging="$(mktemp -d)"
trap 'rm -rf "$staging"' EXIT
mkdir -p "$staging/.apm/skills"
cp -R "$repository_root/skills/." "$staging/.apm/skills/"
# Nix store sources have read-only directories; staging must remain removable.
find "$staging/.apm/skills" -type d -exec chmod u+w {} +
cp "$manifest" "$staging/.apm/apm.yml"
cp "$lockfile" "$staging/.apm/apm.lock.yaml"
HOME="$staging" APM_HOME="$staging/.apm" \
  "$apm" install --global --target agent-skills --only apm --trust-bin --frozen

mkdir -p "$destination"
# Activation and the dev shell supply Nix rsync; macOS rsync fails to delete old
# non-empty skill directories with delayed deletion.
rsync -a --safe-links --delete-delay --delay-updates "$staging/.agents/skills/" "$destination/"
