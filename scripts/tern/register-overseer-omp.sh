#!/usr/bin/env bash

set -euo pipefail

omp=$1
jq=$2
source=$3

# Target the default user registry, not a profile inherited by activation.
unset OMP_PROFILE PI_CODING_AGENT_DIR
cd "$HOME"

# Linking enables the package. The lock retains opt-outs even when `plugin list`
# omits an old link whose target no longer exists.
lock="$HOME/.omp/plugins/omp-plugins.lock.json"
if [[ -f "$lock" ]]; then
  disabled=$("$jq" -r '.plugins["overseer-omp"].enabled == false' "$lock")
  if [[ "$disabled" == true ]]; then
    exit 0
  fi
fi

path=$("$omp" plugin list --json | "$jq" -r 'first(.npm[] | select(.name == "overseer-omp") | .path) // empty')
# Keep the Home Manager path as the link target so pin changes don't need relinking.
if [[ -d "$path" && -L "$path" && $(/usr/bin/readlink "$path") == "$source" ]]; then
  exit 0
fi

"$omp" plugin link "$source"
