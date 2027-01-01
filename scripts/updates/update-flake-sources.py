#!/usr/bin/env python3
"""Update individually reviewable flake and unpacked source pins."""

import argparse
import re
import subprocess
from pathlib import Path
from urllib.parse import quote

from github_plugin_source import HASH, SHA, github, prefetch

ROOT = Path(__file__).resolve().parents[2]
CHANNELS = {
    "nixpkgs": ("NixOS/nixpkgs", "nixos-"),
    "nix-darwin": ("nix-darwin/nix-darwin", "nix-darwin-"),
    "home-manager": ("nix-community/home-manager", "release-"),
}
RELEASES = {
    "brew": ("nix-homebrew.inputs.brew-src", "Homebrew/brew", "", "nix-homebrew/brew-src"),
    "protobuf": ("protobuf36", "protocolbuffers/protobuf", "v", "protobuf36"),
}


def replace_one(text, pattern, replacement):
    result, count = re.subn(pattern, replacement, text, flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"expected exactly one declaration, found {count}: {pattern}")
    return result


def pin_pattern(name, repository, prefix):
    # Match the complete declaration, including its expected repository and version shape.
    version = r"[0-9]+(?:\.[0-9]+)+"
    assignment = re.escape(name) + (r'\s*=\s*\{\s*url' if name == "protobuf36" else r'\.url')
    return rf'(?P<before>^\s*{assignment}\s*=\s*"github:{re.escape(repository)}/{re.escape(prefix)})(?P<version>{version})(?P<after>";)'


def version(value):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", value):
        raise ValueError(f"not a stable numeric version: {value}")
    parts = tuple(map(int, value.split(".")))
    return parts + (0,) * (4 - len(parts))


def current_match(text, pattern):
    matches = list(re.finditer(pattern, text, re.MULTILINE))
    if len(matches) != 1:
        raise ValueError(f"expected exactly one declaration, found {len(matches)}: {pattern}")
    return matches[0]


def update_release(text, lane, api):
    name, repository, prefix, lock_input = RELEASES[lane]
    declaration = re.escape(name) + (r'\s*=' if name == "protobuf36" else r'\.url\s*=')
    current_match(text, rf'^\s*{declaration}')
    pattern = pin_pattern(name, repository, prefix)
    current = current_match(text, pattern)["version"]
    release = api(f"repos/{repository}/releases/latest")
    if release["draft"] or release["prerelease"]:
        raise ValueError(f"{repository}: expected stable release")
    tag = release["tag_name"]
    if not tag.startswith(prefix):
        raise ValueError(f"{repository}: unexpected tag {tag}")
    candidate = tag[len(prefix):]
    if version(candidate) <= version(current):
        return text, []
    return replace_one(text, pattern, lambda m: m["before"] + candidate + m["after"]), [lock_input]


def branches(repository):
    result = subprocess.run(["git", "ls-remote", "--heads", f"https://github.com/{repository}.git"],
                            check=True, capture_output=True, text=True)
    return {line.split("\t", 1)[1].removeprefix("refs/heads/") for line in result.stdout.splitlines()}


def update_channels(text, list_branches):
    patterns, current, available = {}, [], []
    for name, (repository, prefix) in CHANNELS.items():
        current_match(text, rf'^\s*{re.escape(name)}\.url\s*=')
        pattern = rf'(?P<before>^\s*{re.escape(name)}\.url\s*=\s*"github:{re.escape(repository)}/{re.escape(prefix)})(?P<version>[0-9]{{2}}\.[0-9]{{2}})(?P<after>";)'
        patterns[name] = pattern
        current.append(current_match(text, pattern)["version"])
        available.append({branch[len(prefix):] for branch in list_branches(repository)
                          if branch.startswith(prefix) and re.fullmatch(r"[0-9]{2}\.(?:05|11)", branch[len(prefix):])})
    if len(set(current)) != 1:
        raise ValueError("release channel declarations are not aligned")
    candidates = set.intersection(*available)
    newer = [v for v in candidates if version(v) > version(current[0])]
    if not newer:
        return text, []
    target = max(newer, key=version)
    for pattern in patterns.values():
        text = replace_one(text, pattern, lambda m: m["before"] + target + m["after"])
    return text, list(CHANNELS)


def update_unslop(text, api, fetch, check):
    current_match(text, r'^\s*unslopUiSource\s*=')
    pattern = (rf'(?P<before>\bunslopUiSource\s*=\s*pkgs\.fetchFromGitHub\s*\{{\s*'
               rf'owner\s*=\s*"heydamir";\s*repo\s*=\s*"unslop";\s*rev\s*=\s*")'
               rf'(?P<rev>{SHA})(?P<middle>";\s*hash\s*=\s*")(?P<hash>{HASH})(?P<after>";\s*\}};)')
    match = current_match(text, pattern)
    repo = "heydamir/unslop"
    default = api(f"repos/{repo}")["default_branch"]
    revision = api(f"repos/{repo}/commits/{quote(default, safe='')}")["sha"]
    if not re.fullmatch(SHA, revision):
        raise ValueError("invalid default branch commit")
    if revision == match["rev"]:
        return text, False
    status = api(f"repos/{repo}/compare/{match['rev']}...{revision}?per_page=1")["status"]
    if status == "behind":
        return text, False
    if status != "ahead":
        raise ValueError(f"unslop default branch history is {status}")
    if check:
        return text, True
    digest, _ = fetch(f"https://github.com/{repo}/archive/{revision}.tar.gz")
    return replace_one(text, pattern, lambda m: m["before"] + revision + m["middle"] + digest + m["after"]), True


def update(lane, root=ROOT, *, check=False, api=github, list_branches=branches, fetch=prefetch):
    path = root / ("modules/omp.nix" if lane == "unslop" else "flake.nix")
    old = path.read_text()
    if lane == "unslop":
        new, changed = update_unslop(old, api, fetch, check)
        inputs = []
    elif lane == "channels":
        new, inputs = update_channels(old, list_branches)
        changed = bool(inputs)
    else:
        new, inputs = update_release(old, lane, api)
        changed = bool(inputs)
    if changed and not check:
        if inputs:
            lock = root / "flake.lock"
            original_lock = lock.read_bytes()
            try:
                path.write_text(new)
                subprocess.run(["nix", "flake", "update", *inputs], cwd=root, check=True)
            except (OSError, subprocess.CalledProcessError):
                path.write_text(old)
                if not lock.exists() or lock.read_bytes() != original_lock:
                    lock.write_bytes(original_lock)
                raise
        else:
            path.write_text(new)
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lane", choices=[*RELEASES, "channels", "unslop"])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    print(str(update(args.lane, check=args.check)).lower())


if __name__ == "__main__":
    main()
