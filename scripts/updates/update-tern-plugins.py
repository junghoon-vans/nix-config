#!/usr/bin/env python3
"""Update Nix-managed Tern plugins to descendant GitHub stable releases only."""

import argparse
import json
from pathlib import Path
import re
import tomllib
from urllib.parse import quote

from github_plugin_source import HASH, SHA, github, prefetch, source_file


def candidate(repository, current, api):
    release = api(f"repos/{repository}/releases/latest")
    if release["draft"] or release["prerelease"]:
        raise ValueError(f"{repository}: expected a published stable release")
    tag = release["tag_name"]
    revision = api(f"repos/{repository}/commits/{quote(tag, safe='')}")["sha"]
    if not re.fullmatch(SHA, revision):
        raise ValueError(f"{repository}: invalid release commit SHA")
    if revision == current:
        return current, tag
    status = api(f"repos/{repository}/compare/{current}...{revision}?per_page=1")["status"]
    if status == "behind":
        return current, tag
    if status != "ahead":
        raise ValueError(f"{repository}: release {tag} history is {status}")
    return revision, tag


def update(pin_file, *, dry_run=False, check_only=False, api=github, fetch=prefetch):
    plugins = json.loads(pin_file.read_text())
    changes = []
    for plugin_id, plugin in plugins.items():
        if plugin["source"] == "local":
            continue
        if plugin["source"] != "github":
            raise ValueError(f"{plugin_id}: unsupported source {plugin['source']!r}")
        repository, current = plugin["repository"], plugin["revision"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_][A-Za-z0-9._-]*", repository):
            raise ValueError(f"{plugin_id}: invalid GitHub repository")
        if not re.fullmatch(SHA, current) or not re.fullmatch(HASH, plugin["hash"]):
            raise ValueError(f"{plugin_id}: invalid current source pin")
        revision, tag = candidate(repository, current, api)
        if revision == current:
            if not check_only:
                print(f"{plugin_id}: retaining {current} (latest release: {tag})")
            continue
        changes.append(f"{plugin_id}: {tag} ({current} → {revision})")
        if check_only:
            continue
        artifact_hash, source = fetch(f"https://github.com/{repository}/archive/{revision}.tar.gz")
        directory = Path(plugin.get("directory", ""))
        manifest = tomllib.loads(source_file(source, directory / "plugin.toml").read_text())
        if manifest.get("schema") != 1 or manifest.get("id") != plugin_id:
            raise ValueError(f"{plugin_id}: expected schema 1 manifest with matching ID")
        entries = [manifest[field] for field in ("host", "window") if field in manifest]
        for entry in entries + manifest.get("styles", []):
            source_file(source, directory / entry)
        plugin.update(revision=revision, hash=artifact_hash)

    if check_only:
        return bool(changes)
    # Leave the entire pin file untouched if any candidate fails validation.
    if changes and not dry_run:
        pin_file.write_text(json.dumps(plugins, indent=2) + "\n")
    print("\n".join(changes) if changes else "No Tern plugin pin changes")
    return bool(changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="inspect updates without modifying pins")
    mode.add_argument("--check", action="store_true", help="report release changes without fetching sources")
    args = parser.parse_args()
    changed = update(Path(__file__).resolve().parents[2] / "modules/tern-plugins.json",
                     dry_run=args.dry_run, check_only=args.check)
    if args.check:
        print(str(changed).lower())


if __name__ == "__main__":
    main()
