#!/usr/bin/env bash

set -euo pipefail

omp=$1
jq=$2
source=$3

# Target the default user registry, not a profile inherited by activation.
unset OMP_PROFILE PI_CODING_AGENT_DIR
cd "$HOME"

entry=$("$omp" plugin list --json | "$jq" -ce 'first(.npm[] | select(.name == "overseer-omp")) // {}')
path=$("$jq" -r '.path // empty' <<< "$entry")

# Keep the Home Manager path as the link target so pin changes don't need relinking.
if [[ -d "$path" && -L "$path" && $(/usr/bin/readlink "$path") == "$source" ]]; then
  exit 0
fi

"$omp" plugin link "$source"
if [[ $("$jq" -r '.enabled' <<< "$entry") == false ]]; then
  "$omp" plugin disable overseer-omp
fi
