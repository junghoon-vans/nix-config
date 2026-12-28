#!/usr/bin/env bash

set -euo pipefail

script_dir="$(dirname "${BASH_SOURCE[0]}")"
cd "$script_dir/../.."

bash_scripts=(
  .github/scripts/detect-nix-config-changes
  .github/scripts/require-nix-validation
  home/.local/bin/weekly-disk-maintenance
  scripts/apm/check.sh
  scripts/apm/install.sh
  scripts/apm/setup-apm.sh
  scripts/dock/update-stacks.sh
  scripts/ego/ego-browser.sh
  scripts/ego/check-migration.sh
  scripts/homebrew/patch-runtime.sh
  scripts/homebrew/check-runtime.sh
  scripts/hermes/build-gateway-app.sh
  scripts/homebrew/update.sh
  scripts/karabiner/seed-config.sh
  scripts/nix/bootstrap.sh
  scripts/nix/determinate-nix.sh
  scripts/nix/home-manager-backups-cleanup.sh
  scripts/nix/install-logi-options-plus.sh
  scripts/nix/passwordless-sudo.sh
  scripts/updates/open-update-pr.sh
  scripts/updates/publish-model-update.sh
  scripts/validation/check.sh
  scripts/zed/install-gno-extension.sh
)

for script in "${bash_scripts[@]}"; do
  bash -n "$script"
done
shellcheck --shell=bash "${bash_scripts[@]}"
zsh -n home/.zshrc

bun test scripts/validation/pr-workflow.test.ts scripts/slack-review/publish.test.mjs
python3 -B -m unittest discover -s scripts/validation -p 'test_*.py'
python3 -B -m unittest discover -s scripts/nix -p 'test_*.py'
python3 -B -m unittest discover -s scripts/karabiner -p 'test_*.py'
python3 -B -m unittest discover -s scripts/dock -p 'test_*.py'
python3 -B -m unittest discover -s scripts/maintenance -p 'test_*.py'
homebrew_store="$(nix build --no-link --print-out-paths .#homebrew)"
export HOMEBREW_TEST_BREW="$homebrew_store/bin/brew"
python3 -B -m unittest discover -s scripts/updates -p 'test_*.py'
python3 -B -m unittest discover -s scripts/hermes -p 'test_*.py'
python3 -B -m unittest discover -s scripts/homebrew -p 'test_*.py'
python3 -B scripts/validation/check-doc-version-drift.py
python3 -B scripts/validation/check-release-pins.py
python3 -B scripts/validation/check-darwin-release-refs.py
python3 -B scripts/docs/update-inventory.py --check
python3 -B scripts/updates/update-fixed-release.py --help >/dev/null
python3 -B scripts/updates/update-tagged-skills.py --help >/dev/null
python3 -B scripts/updates/collect-model-support.py --help >/dev/null
python3 -B scripts/updates/update-models.py --help >/dev/null
python3 -B scripts/updates/update-mcp-versions.py --help >/dev/null

nix_files=()
while IFS= read -r file; do
  if [[ -f "$file" ]]; then
    nix_files+=("$file")
  fi
done < <(git ls-files -- '*.nix')
if [ "${#nix_files[@]}" -gt 0 ]; then
  nixfmt --check "${nix_files[@]}"
fi
statix check .
deadnix .
nix flake metadata --no-write-lock-file
