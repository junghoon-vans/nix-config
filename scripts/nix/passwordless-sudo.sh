#!/bin/bash
set -euo pipefail
export LC_ALL=C

user=${SUDO_USER:-}
if [[ $EUID != 0 || ! $user =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ ]]; then
  printf '%s\n' 'Run this helper through sudo from a named local account.' >&2
  exit 1
fi

# An unmanaged drop-in persists across nix-darwin switches.
dir=/private/etc/sudoers.d
name="90-nix-config-passwordless-$user"
policy="$dir/$name"

case "${1:-}" in
  enable)
    umask 077
    staged=$(/usr/bin/mktemp "$dir/.nix-config-passwordless.XXXXXXXX")
    trap '/bin/rm -f -- "$staged"' EXIT

    printf '%s ALL=(ALL:ALL) NOPASSWD: ALL\n' "$user" > "$staged"
    /usr/sbin/chown root:wheel "$staged"
    /bin/chmod 0440 "$staged"
    /usr/sbin/visudo -csf "$staged" > /dev/null
    /bin/mv -f -- "$staged" "$policy"

    # Check inclusion and syntax without rechecking modes of nix-darwin's store links.
    if ! /usr/sbin/visudo -cf /private/etc/sudoers | /usr/bin/grep -Fx \
      -e "$policy: parsed OK" -e "/etc/sudoers.d/$name: parsed OK" > /dev/null; then
      /bin/rm -f -- "$policy"
      printf '%s\n' 'The system sudoers did not validate the new drop-in; no exception was installed.' >&2
      exit 1
    fi
    ;;
  disable)
    /bin/rm -f -- "$policy"
    ;;
  *)
    printf '%s\n' 'Usage: passwordless-sudo.sh {enable|disable}' >&2
    exit 2
    ;;
esac
