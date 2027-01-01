"""Validate a Tern plugin manifest against the pinned runtime."""

from pathlib import Path
import re
import sys
import tomllib


def version(value):
    """Return a SemVer precedence key, rejecting malformed version strings."""
    if not isinstance(value, str):
        raise ValueError(f"invalid Tern version: {value!r}")
    match = re.fullmatch(
        r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
        r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
        r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", value,
    )
    if not match:
        raise ValueError(f"invalid Tern version: {value!r}")
    prerelease = match.group(4)
    identifiers = []
    if prerelease:
        for identifier in prerelease.split("."):
            if identifier.isascii() and identifier.isdigit():
                if len(identifier) > 1 and identifier.startswith("0"):
                    raise ValueError(f"invalid Tern version: {value!r}")
                identifiers.append((0, int(identifier)))
            else:
                identifiers.append((1, identifier))
    return (*map(int, match.group(1, 2, 3)), prerelease is None, tuple(identifiers))


def compatible(manifest, plugin_id, tern_version):
    if manifest.get("schema") != 1 or manifest.get("id") != plugin_id:
        raise ValueError(f"{plugin_id}: expected schema 1 manifest with matching ID")
    if "min_tern_version" not in manifest:
        return True
    return version(manifest["min_tern_version"]) <= tern_version


if __name__ == "__main__":
    path, plugin_id, tern_version = sys.argv[1:]
    manifest = tomllib.loads(Path(path).read_text())
    try:
        if not compatible(manifest, plugin_id, version(tern_version)):
            raise ValueError(f"{plugin_id} requires Tern {manifest['min_tern_version']}; pinned {tern_version}")
    except ValueError as error:
        raise SystemExit(str(error)) from error
