#!/usr/bin/env python3

import argparse
import base64
import hashlib
import json
import os
import plistlib
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

SPECS = {
    "agent-desktop": ("vercel-labs/agent-desktop", "v", "agent-desktop-v{version}-aarch64-apple-darwin.tar.gz"),
    "apm": ("microsoft/apm", "v", "apm-darwin-arm64.tar.gz"),
    "bun": ("oven-sh/bun", "bun-v", "bun-darwin-aarch64.zip"),
    "gnomcp": ("gnoverse/gno-mcp", "v", "gno-mcp_darwin_arm64.tar.gz"),
    "officecli": ("iOfficeAI/OfficeCLI", "v", "officecli-mac-arm64"),
    "omp": ("can1357/oh-my-pi", "v", "omp-darwin-arm64"),
    "sem": ("Ataraxy-Labs/sem", "v", "sem-darwin-arm64.tar.gz"),
}

LOGI_PACKAGE = "logi-options-plus"
LOGI_ARCHIVE = "https://download01.logi.com/web/ftp/pub/techsupport/optionsplus/logioptionsplus_installer_offline.zip"
OPENMARKET_BASE = "https://assets.openmarket.xyz/desktop/stable"
MONITOR_PACKAGE = "omp-pr-monitor"
OPENMARKET_PACKAGE = "openmarket"
SEMVER = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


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


def verify_arm64(binary: Path) -> None:
    # Xcode's cctools lipo consumes the arguments after -verify_arch as architectures.
    subprocess.run(["/usr/bin/lipo", str(binary), "-verify_arch", "arm64"], check=True)


def logi_installer_version(archive: str) -> str:
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(["/usr/bin/ditto", "-x", "-k", archive, directory], check=True)
        app = Path(directory) / "logioptionsplus_installer_offline.app"
        subprocess.run([
            "/usr/bin/codesign", "--verify", "--deep", "--strict",
            "-R", '=anchor apple generic and certificate leaf[subject.OU] = "QED4VVPZWA"', str(app),
        ], check=True)
        verify_arm64(app / "Contents/MacOS/logioptionsplus_installer")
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


def read_url(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "nix-config-updater"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def stable_version(version: object) -> str:
    if not isinstance(version, str) or not SEMVER.fullmatch(version):
        raise ValueError(f"unexpected stable version: {version!r}")
    return version


def is_newer(candidate: str, pinned: str) -> bool:
    return tuple(map(int, candidate.split("."))) > tuple(map(int, stable_version(pinned).split(".")))


def npm_monitor_release() -> tuple[str, str]:
    metadata = json.loads(read_url("https://registry.npmjs.org/@sesori%2fpr-monitor-pi/latest"))
    version = stable_version(metadata["version"])
    url = f"https://registry.npmjs.org/@sesori/pr-monitor-pi/-/pr-monitor-pi-{version}.tgz"
    if metadata["dist"]["tarball"] != url:
        raise ValueError("npm metadata points to an unexpected tarball")
    return version, url


def prefetch_unpack(url: str) -> str:
    result = subprocess.run(
        ["nix-prefetch-url", "--unpack", url],
        check=True, capture_output=True, text=True,
    )
    converted = subprocess.run(
        ["nix", "hash", "convert", "--hash-algo", "sha256", "--to", "sri", result.stdout.strip()],
        check=True, capture_output=True, text=True,
    )
    return converted.stdout.strip()


def openmarket_release() -> tuple[str, str, bytes]:
    # electron-builder's stable feed lists a SHA-512 for each versioned artifact.
    feed = read_url(f"{OPENMARKET_BASE}/latest-mac.yml").decode("utf-8")
    versions = re.findall(r"^version: ([0-9]+\.[0-9]+\.[0-9]+)\s*$", feed, re.MULTILINE)
    if len(versions) != 1:
        raise ValueError("OpenMarket feed has no unique stable version")
    version = stable_version(versions[0])
    name = f"OpenMarket-{version}-mac-arm64.dmg"
    entries = re.findall(r"^  - url: ([^\s]+)\s*\n    sha512: ([A-Za-z0-9+/=]+)\s*$", feed, re.MULTILINE)
    hashes = [digest for filename, digest in entries if filename == name]
    if len(hashes) != 1:
        raise ValueError("OpenMarket feed has no unique ARM64 DMG")
    try:
        digest = base64.b64decode(hashes[0], validate=True)
    except ValueError as error:
        raise ValueError("invalid OpenMarket feed hash") from error
    if len(digest) != 64:
        raise ValueError("invalid OpenMarket feed hash")
    return version, f"{OPENMARKET_BASE}/{name}", digest


def verify_openmarket(archive: str, version: str, expected_hash: bytes) -> None:
    digest = hashlib.sha512()
    with open(archive, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.digest() != expected_hash:
        raise ValueError("OpenMarket DMG does not match the stable feed")
    with tempfile.TemporaryDirectory() as directory:
        mount = Path(directory) / "mount"
        subprocess.run(["/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", str(mount), archive],
                       check=True, capture_output=True)
        try:
            app = mount / "OpenMarket.app"
            subprocess.run([
                "/usr/bin/codesign", "--verify", "--deep", "--strict", "-R",
                '=anchor apple generic and identifier "xyz.openmarket.desktop" and certificate leaf[subject.OU] = "2W7N259A7A"',
                str(app),
            ], check=True)
            with (app / "Contents/Info.plist").open("rb") as plist:
                actual = plistlib.load(plist).get("CFBundleShortVersionString")
            if actual != version:
                raise ValueError(f"OpenMarket bundle version {actual!r} does not match {version}")
            verify_arm64(app / "Contents/MacOS/OpenMarket")
        finally:
            subprocess.run(["/usr/bin/hdiutil", "detach", str(mount)], check=True, capture_output=True)


def update_special_pin(package: str, current: dict, check: bool) -> dict | bool:
    if package == MONITOR_PACKAGE:
        version, url = npm_monitor_release()
        newer = is_newer(version, current["version"])
        if check:
            return newer
        if not newer:
            return current
        return {"version": version, "hash": prefetch_unpack(url)}

    version, url, digest = openmarket_release()
    newer = is_newer(version, current["version"])
    if check:
        return newer
    if not newer:
        return current
    artifact = prefetch_file(url)
    verify_openmarket(artifact["storePath"], version, digest)
    return {"version": version, "hash": artifact["hash"]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("package", choices=sorted([*SPECS, LOGI_PACKAGE, MONITOR_PACKAGE, OPENMARKET_PACKAGE]))
    parser.add_argument("--check", action="store_true", help="report whether a new release exists without fetching its asset")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    manifest_path = root / "release-pins.json"
    manifest = json.loads(manifest_path.read_text())
    if args.package in (MONITOR_PACKAGE, OPENMARKET_PACKAGE):
        current = manifest[args.package]
        updated = update_special_pin(args.package, current, args.check)
        if args.check:
            print(str(updated).lower())
        else:
            if updated != current:
                manifest[args.package] = updated
                manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
            print(updated["version"])
        return

    if args.package == LOGI_PACKAGE:
        current = manifest[LOGI_PACKAGE]
        if args.check:
            changed = logi_archive_version(LOGI_ARCHIVE) != current["archiveVersion"]
            print(str(changed).lower())
            return
        updated = update_logi_pin(current)
        if updated != current:
            manifest[LOGI_PACKAGE] = updated
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        print(updated["version"])
        return

    repository, tag_prefix, asset_template = SPECS[args.package]
    release = github_json(f"/repos/{repository}/releases/latest")
    tag = release["tag_name"]
    if not tag.startswith(tag_prefix):
        raise SystemExit(f"unexpected {repository} release tag: {tag}")
    version = stable_version(tag.removeprefix(tag_prefix))
    pinned = manifest[args.package]["version"]
    if not is_newer(version, pinned):
        print("false" if args.check else pinned)
        return
    asset_name = asset_template.format(version=version)
    try:
        url = next(asset["browser_download_url"] for asset in release["assets"] if asset["name"] == asset_name)
    except StopIteration as error:
        raise SystemExit(f"release {tag} has no {asset_name} asset") from error
    if args.check:
        print("true")
        return

    updated = {"version": version, "hash": prefetch_file(url)["hash"]}
    if args.package == "officecli":
        skill_url = f"https://raw.githubusercontent.com/{repository}/{tag}/skills/officecli/SKILL.md"
        updated["skillHash"] = prefetch_file(skill_url)["hash"]
    if args.package == "sem":
        license_url = f"https://raw.githubusercontent.com/{repository}/{tag}/LICENSE-MIT"
        updated["licenseHash"] = prefetch_file(license_url)["hash"]
    manifest[args.package] = updated
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(version)


if __name__ == "__main__":
    main()
