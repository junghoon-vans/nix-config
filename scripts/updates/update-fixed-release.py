#!/usr/bin/env python3

import argparse
import json
import os
import plistlib
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

SPECS = {
    "agent-desktop": ("vercel-labs/agent-desktop", "v", "agent-desktop-v{version}-aarch64-apple-darwin.tar.gz", False),
    "apm": ("microsoft/apm", "v", "apm-darwin-arm64.tar.gz", False),
    "bun": ("oven-sh/bun", "bun-v", "bun-darwin-aarch64.zip", True),
    "gnomcp": ("gnoverse/gno-mcp", "v", "gno-mcp_darwin_arm64.tar.gz", False),
    "officecli": ("iOfficeAI/OfficeCLI", "v", "officecli-mac-arm64", False),
    "omp": ("can1357/oh-my-pi", "v", "omp-darwin-arm64", False),
    "paseo": ("getpaseo/paseo", "v", "Paseo-{version}-arm64.dmg", False),
}

LOGI_PACKAGE = "logi-options-plus"
LOGI_ARCHIVE = "https://download01.logi.com/web/ftp/pub/techsupport/optionsplus/logioptionsplus_installer_offline.zip"


def prefetch_file(url: str, *options: str) -> dict:
    result = subprocess.run(
        ["nix", "store", "prefetch-file", "--json", *options, url],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def logi_archive_version(url: str) -> str:
    request = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(request, timeout=30) as response:
        version = response.headers.get("x-amz-version-id", "")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", version) or version == "null":
        raise ValueError("Logitech CDN did not return an immutable archive version ID")
    return version


def logi_installer_version(archive: str) -> str:
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(["/usr/bin/ditto", "-x", "-k", archive, directory], check=True)
        app = Path(directory) / "logioptionsplus_installer_offline.app"
        subprocess.run([
            "/usr/bin/codesign", "--verify", "--deep", "--strict",
            "-R", '=anchor apple generic and certificate leaf[subject.OU] = "QED4VVPZWA"', str(app),
        ], check=True)
        binary = app / "Contents/MacOS/logioptionsplus_installer"
        subprocess.run(["/usr/bin/lipo", "-verify_arch", "arm64", str(binary)], check=True)
        with (app / "Contents/Info.plist").open("rb") as plist:
            version = plistlib.load(plist).get("CFBundleVersion")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", version):
        raise ValueError(f"unexpected Logitech installer version: {version!r}")
    return version


def update_logi_pin(current: dict) -> dict:
    archive_version = logi_archive_version(LOGI_ARCHIVE)
    if archive_version == current["archiveVersion"]:
        return current

    url = f"{LOGI_ARCHIVE}?versionId={archive_version}"
    if logi_archive_version(url) != archive_version:
        raise ValueError("Logitech CDN did not return the requested archive version")
    artifact = prefetch_file(url, "--name", "logi-options-plus-offline.zip")
    version = logi_installer_version(artifact["storePath"])
    if tuple(map(int, version.split("."))) < tuple(map(int, current["version"].split("."))):
        raise ValueError(f"Logitech installer would downgrade {current['version']} to {version}")
    return {"version": version, "archiveVersion": archive_version, "hash": artifact["hash"]}


def github_json(path: str) -> dict:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "nix-config-updater"}
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"https://api.github.com{path}", headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("package", choices=sorted([*SPECS, LOGI_PACKAGE]))
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    manifest_path = root / "release-pins.json"
    manifest = json.loads(manifest_path.read_text())
    if args.package == LOGI_PACKAGE:
        current = manifest[LOGI_PACKAGE]
        updated = update_logi_pin(current)
        if updated != current:
            manifest[LOGI_PACKAGE] = updated
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        print(updated["version"])
        return

    repository, tag_prefix, asset_template, unpack = SPECS[args.package]
    release = github_json(f"/repos/{repository}/releases/latest")
    tag = release["tag_name"]
    if not tag.startswith(tag_prefix):
        raise SystemExit(f"unexpected {repository} release tag: {tag}")
    version = tag.removeprefix(tag_prefix)
    asset_name = asset_template.format(version=version)
    try:
        url = next(asset["browser_download_url"] for asset in release["assets"] if asset["name"] == asset_name)
    except StopIteration as error:
        raise SystemExit(f"release {tag} has no {asset_name} asset") from error

    prefetched = prefetch_file(url)
    artifact_hash = prefetched["hash"]
    if unpack:
        with tempfile.TemporaryDirectory() as temporary_directory:
            unpacked = Path(temporary_directory) / "unpacked"
            unpacked.mkdir()
            subprocess.run(
                ["unzip", "-qq", prefetched["storePath"], "-d", unpacked],
                check=True,
            )
            subprocess.run(["chmod", "-R", "+w", unpacked], check=True)
            artifact_hash = subprocess.run(
                ["nix", "hash", "path", unpacked],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

    manifest[args.package] = {"version": version, "hash": artifact_hash}
    if args.package == "officecli":
        skill_url = f"https://raw.githubusercontent.com/{repository}/{tag}/skills/officecli/SKILL.md"
        skill = subprocess.run(
            ["nix", "store", "prefetch-file", "--json", skill_url],
            check=True, capture_output=True, text=True,
        )
        manifest[args.package]["skillHash"] = json.loads(skill.stdout)["hash"]
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(version)


if __name__ == "__main__":
    main()
