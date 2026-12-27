#!/usr/bin/env bash
set -euo pipefail

archive=$1
version=$2
brew=$3
primary_user=$4
receipt=/var/db/nix-config-logi-options-plus
frontend=/Applications/logioptionsplus.app
agent='/Library/Application Support/Logitech.localized/LogiOptionsPlus/logioptionsplus_agent.app'

installed_version() {
  /usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$1/Contents/Info.plist" 2>/dev/null
}

brew_casks=
if [[ -x "$brew" ]]; then
  brew_casks=$(/usr/bin/sudo --user="$primary_user" --set-home "$brew" list --cask)
fi
brew_managed=false
while IFS= read -r cask; do
  if [[ "$cask" == logi-options+ ]]; then
    brew_managed=true
    break
  fi
done <<<"$brew_casks"

if ! "$brew_managed" && [[ -f "$receipt" && $(<"$receipt") == "$archive" &&
  $(installed_version "$frontend") == "$version" && $(installed_version "$agent") == "$version" ]]; then
  exit 0
fi

stage=$(/usr/bin/mktemp -d /private/var/tmp/nix-logi-options-plus.XXXXXXXX)
trap '/bin/rm -rf -- "$stage"' EXIT
/usr/bin/ditto -x -k "$archive" "$stage"
installer="$stage/logioptionsplus_installer_offline.app"
/usr/bin/codesign --verify --deep --strict \
  -R '=anchor apple generic and certificate leaf[subject.OU] = "QED4VVPZWA"' "$installer"
if [[ $(installed_version "$installer") != "$version" ]]; then
  printf 'Logi Options+: offline installer does not match pinned version %s\n' "$version" >&2
  exit 1
fi

# Only remove the old cask after the replacement is available locally. Do not zap user settings.
if "$brew_managed"; then
  /usr/bin/sudo --user="$primary_user" --set-home "$brew" uninstall --cask logi-options+
fi
"$installer/Contents/MacOS/logioptionsplus_installer" --quiet
if [[ $(installed_version "$frontend") != "$version" || $(installed_version "$agent") != "$version" ]]; then
  printf 'Logi Options+: installer did not deploy app and agent version %s\n' "$version" >&2
  exit 1
fi
printf '%s\n' "$archive" >"$stage/receipt"
/usr/bin/install -m 0644 "$stage/receipt" "$receipt"
