#!/usr/bin/env bash
set -euo pipefail

source_config=$1
config_dir=$2
config_file=$config_dir/karabiner.json

if [[ -e "$config_file" || -L "$config_file" ]]; then
    exit 0
fi

umask 077
mkdir -p "$config_dir"
staging=$(mktemp -d "$config_dir/.karabiner-seed.XXXXXXXX")
trap 'rm -f "$staging/karabiner.json"; rmdir "$staging"' EXIT
install -m 600 "$source_config" "$staging/karabiner.json"
# Publish the complete file without replacing a config that appeared meanwhile.
ln "$staging/karabiner.json" "$config_dir/"
