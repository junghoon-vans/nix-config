#!/usr/bin/env python3
"""Reject mismatched release branches before starting Darwin builds."""

import json
import re
from pathlib import Path


lock = json.loads(Path("flake.lock").read_text())
nodes = lock["nodes"]
inputs = nodes[lock["root"]]["inputs"]
releases = {}
for name, prefix in (
    ("nixpkgs", "nixos-"),
    ("nix-darwin", "nix-darwin-"),
    ("home-manager", "release-"),
):
    ref = nodes[inputs[name]]["original"].get("ref", "")
    match = re.fullmatch(rf"{prefix}(\d{{2}}\.\d{{2}})", ref)
    if not match:
        raise SystemExit(f"{name}: expected a {prefix}YY.MM release branch, got {ref!r}")
    releases[name] = match[1]

refs = ", ".join(f"{name} {release}" for name, release in releases.items())
if len(set(releases.values())) != 1:
    raise SystemExit(f"Darwin release branches must match: {refs}")
print(f"Darwin release branches match: {refs}.")
