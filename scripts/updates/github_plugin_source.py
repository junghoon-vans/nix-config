"""Resolve and inspect pinned GitHub plugin sources without executing them."""

import json
from pathlib import Path
import re
import subprocess

SHA = r"[0-9a-f]{40}"
HASH = r"sha256-[A-Za-z0-9+/]{43}="


def github(path):
    result = subprocess.run(["gh", "api", path], check=True, stdout=subprocess.PIPE, text=True)
    return json.loads(result.stdout)


def prefetch(url):
    result = subprocess.run(
        ["nix", "store", "prefetch-file", "--unpack", "--json", url],
        check=True, stdout=subprocess.PIPE, text=True,
    )
    data = json.loads(result.stdout)
    if not re.fullmatch(HASH, data["hash"]):
        raise ValueError("Nix returned an invalid SHA-256 hash")
    return data["hash"], Path(data["storePath"])


def source_file(source, relative):
    path = (source / relative).resolve()
    if not path.is_relative_to(source.resolve()) or not path.is_file():
        raise ValueError(f"missing or escaping plugin source file: {relative}")
    return path
