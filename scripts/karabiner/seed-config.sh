#!/usr/bin/env bash
set -euo pipefail

source_config=$1
config_dir=$2
source_hash=$3
config_file=$config_dir/karabiner.json
state_file=$config_dir/.nix-config-sha256

if [[ -L "$config_file" || ( -e "$config_file" && ! -f "$config_file" ) ]]; then
    exit 0
fi

applied_hash=
if [[ -f "$state_file" ]]; then
    applied_hash=$(cat "$state_file")
fi
if [[ -f "$config_file" && "$applied_hash" == "$source_hash" ]]; then
    exit 0
fi

umask 077
mkdir -p "$config_dir"
staging=$(mktemp -d "$config_dir/.karabiner-seed.XXXXXXXX")
trap 'rm -f "$staging/karabiner.json" "$staging/.nix-config-sha256"; rmdir "$staging"' EXIT

if [[ ! -e "$config_file" ]]; then
    install -m 600 "$source_config" "$staging/karabiner.json"
    # Publish the complete file without replacing a config that appeared meanwhile.
    ln "$staging/karabiner.json" "$config_dir/"
elif [[ -n "$applied_hash" ]]; then
    install -m 600 "$source_config" "$staging/karabiner.json"
    mv -f "$staging/karabiner.json" "$config_dir/"
fi

# On first activation an existing local file is kept; record the current baseline.
printf '%s\n' "$source_hash" > "$staging/.nix-config-sha256"
mv -f "$staging/.nix-config-sha256" "$config_dir/"
