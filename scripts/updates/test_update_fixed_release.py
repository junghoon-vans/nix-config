import base64
import hashlib
import importlib.util
import json
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("update_fixed_release", Path(__file__).with_name("update-fixed-release.py"))
updater = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(updater)


class LogiUpdateTests(unittest.TestCase):
    current = {"version": "3.9.9", "archiveVersion": "previous", "hash": "sha256-previous"}
    artifact = {"storePath": "/nix/store/candidate", "hash": "sha256-candidate"}

    def test_current_archive_does_not_trigger_a_large_download(self):
        with (
            patch.object(updater, "logi_archive_version", return_value="previous"),
            patch.object(updater, "prefetch_file") as download,
        ):
            self.assertEqual(updater.update_logi_pin(self.current), self.current)
        download.assert_not_called()

    def test_cdn_must_confirm_the_versioned_url_before_download(self):
        with (
            patch.object(updater, "logi_archive_version", side_effect=["candidate", "other"]),
            patch.object(updater, "prefetch_file") as download,
            self.assertRaisesRegex(ValueError, "requested archive version"),
        ):
            updater.update_logi_pin(self.current)
        download.assert_not_called()

    def test_unsupported_cdn_version_headers_are_rejected(self):
        with patch.object(updater.urllib.request, "urlopen") as request:
            response = request.return_value.__enter__.return_value
            for headers in ({}, {"x-amz-version-id": "null"}, {"x-amz-version-id": "x&versionId=y"}):
                with self.subTest(headers=headers), self.assertRaisesRegex(ValueError, "immutable archive version"):
                    response.headers = headers
                    updater.logi_archive_version(updater.LOGI_ARCHIVE)

    def test_verified_release_and_same_version_repack_both_pin_the_exact_download(self):
        for version in ("3.10.0", "3.9.9"):
            with (
                self.subTest(version=version),
                patch.object(updater, "logi_archive_version", return_value="candidate"),
                patch.object(updater, "prefetch_file", return_value=self.artifact) as download,
                patch.object(updater, "logi_installer_version", return_value=version) as verify,
            ):
                self.assertEqual(updater.update_logi_pin(self.current), {
                    "version": version, "archiveVersion": "candidate", "hash": "sha256-candidate",
                })
                download.assert_called_once_with(
                    f"{updater.LOGI_ARCHIVE}?versionId=candidate", "--name", "logi-options-plus-offline.zip",
                )
                verify.assert_called_once_with(self.artifact["storePath"])

    def test_downgrade_is_rejected(self):
        with (
            patch.object(updater, "logi_archive_version", return_value="candidate"),
            patch.object(updater, "prefetch_file", return_value=self.artifact),
            patch.object(updater, "logi_installer_version", return_value="3.8.100"),
            self.assertRaisesRegex(ValueError, "would downgrade"),
        ):
            updater.update_logi_pin(self.current)

    def test_invalid_signature_or_architecture_blocks_the_update(self):
        for command in ("codesign", "lipo"):
            with (
                self.subTest(command=command),
                patch.object(updater, "logi_archive_version", return_value="candidate"),
                patch.object(updater, "prefetch_file", return_value=self.artifact),
                patch.object(updater, "logi_installer_version", side_effect=subprocess.CalledProcessError(1, command)),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                updater.update_logi_pin(self.current)


class DesktopReleaseTests(unittest.TestCase):
    current = {"version": "1.0.0", "hash": "sha256-old"}

    def test_feed_requires_unique_versioned_arm_dmg_and_valid_sha512(self):
        digest = base64.b64encode(b"x" * 64).decode()
        feed = f"version: 1.2.3\nfiles:\n  - url: OpenMarket-1.2.3-mac-arm64.dmg\n    sha512: {digest}\n"
        with patch.object(updater, "read_url", return_value=feed.encode()):
            self.assertEqual(updater.openmarket_release(), (
                "1.2.3", f"{updater.OPENMARKET_BASE}/OpenMarket-1.2.3-mac-arm64.dmg", b"x" * 64,
            ))
        for invalid in (feed.replace("1.2.3-mac-arm64", "1.2.4-mac-arm64"),
                        feed + feed, feed.replace(digest, "YWJj")):
            with self.subTest(invalid=invalid), patch.object(updater, "read_url", return_value=invalid.encode()):
                with self.assertRaises(ValueError):
                    updater.openmarket_release()

    def test_openmarket_hash_mismatch_prevents_mount(self):
        with tempfile.NamedTemporaryFile() as archive:
            archive.write(b"wrong")
            archive.flush()
            with patch.object(updater.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "stable feed"):
                updater.verify_openmarket(archive.name, "1.2.3", hashlib.sha512(b"right").digest())
            run.assert_not_called()

    def test_openmarket_signature_and_bundle_checked_before_accepting_dmg(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "candidate.dmg"
            archive.write_bytes(b"candidate")
            app = root / "mount/OpenMarket.app/Contents"
            app.mkdir(parents=True)
            (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "1.2.3"}))
            with (
                patch.object(updater.tempfile, "TemporaryDirectory") as temp,
                patch.object(updater.subprocess, "run") as run,
            ):
                temp.return_value.__enter__.return_value = directory
                updater.verify_openmarket(str(archive), "1.2.3", hashlib.sha512(b"candidate").digest())
                commands = [call.args[0] for call in run.call_args_list]
                self.assertIn('certificate leaf[subject.OU] = "2W7N259A7A"', " ".join(commands[1]))
                self.assertEqual(commands[2], [
                    "/usr/bin/lipo", str(app / "MacOS/OpenMarket"), "-verify_arch", "arm64",
                ])
                self.assertEqual(commands[3][1], "detach")
                (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "1.2.2"}))
                with self.assertRaisesRegex(ValueError, "bundle version"):
                    updater.verify_openmarket(str(archive), "1.2.3", hashlib.sha512(b"candidate").digest())
                self.assertEqual(run.call_args_list[-1].args[0][1], "detach")

    def test_openmarket_verification_failure_never_produces_a_pin(self):
        for failure in (ValueError("bundle version"), subprocess.CalledProcessError(1, "codesign")):
            with (
                self.subTest(failure=failure),
                patch.object(updater, "openmarket_release", return_value=("1.2.3", "url", b"x" * 64)),
                patch.object(updater, "prefetch_file", return_value={"storePath": "/candidate", "hash": "sha256-new"}),
                patch.object(updater, "verify_openmarket", side_effect=failure),
                self.assertRaises(type(failure)),
            ):
                updater.update_special_pin("openmarket", self.current, False)
            self.assertEqual(self.current, {"version": "1.0.0", "hash": "sha256-old"})

    def test_npm_requires_stable_version_and_canonical_tarball(self):
        for version, url in (("1.2.3-beta.1", "https://example.org/tgz"), ("1.2.3", "https://example.org/tgz")):
            metadata = json.dumps({"version": version, "dist": {"tarball": url}}).encode()
            with self.subTest(version=version), patch.object(updater, "read_url", return_value=metadata):
                with self.assertRaises(ValueError):
                    updater.npm_monitor_release()

    def test_desktop_feeds_do_not_downgrade_or_refetch_current_version(self):
        current = {"version": "1.10.0", "hash": "sha256-old"}
        for version in ("1.9.9", "1.10.0"):
            with (
                self.subTest(version=version),
                patch.object(updater, "npm_monitor_release", return_value=(version, "npm-url")),
                patch.object(updater, "openmarket_release", return_value=(version, "dmg-url", b"x" * 64)),
                patch.object(updater, "prefetch_unpack") as unpack,
                patch.object(updater, "prefetch_file") as download,
            ):
                for package in ("omp-pr-monitor", "openmarket"):
                    self.assertFalse(updater.update_special_pin(package, current, True))
                    self.assertEqual(updater.update_special_pin(package, current, False), current)
                unpack.assert_not_called()
                download.assert_not_called()

    def test_newer_npm_version_updates_the_pin_with_unpacked_hash(self):
        with (
            patch.object(updater, "npm_monitor_release", return_value=("1.10.0", "npm-url")),
            patch.object(updater, "prefetch_unpack", return_value="sha256-new") as unpack,
        ):
            current = {"version": "1.9.9", "hash": "sha256-old"}
            self.assertTrue(updater.update_special_pin("omp-pr-monitor", current, True))
            unpack.assert_not_called()
            self.assertEqual(updater.update_special_pin("omp-pr-monitor", current, False),
                             {"version": "1.10.0", "hash": "sha256-new"})
            unpack.assert_called_once_with("npm-url")

    def test_rolled_back_github_latest_does_not_update_release_pin(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "release-pins.json"
            original = {"sem": {"version": "1.10.0", "hash": "old", "licenseHash": "license"}}
            manifest.write_text(json.dumps(original))
            for args, output in [(["--check"], "false"), ([], "1.10.0")]:
                with (
                    self.subTest(args=args),
                    patch.object(updater, "__file__", str(root / "scripts/updates/update-fixed-release.py")),
                    patch("sys.argv", ["updater", "sem", *args]),
                    patch.object(updater, "github_json", return_value={"tag_name": "v1.9.9", "assets": []}),
                    patch.object(updater, "prefetch_file") as download,
                    patch("builtins.print") as log,
                ):
                    updater.main()
                    log.assert_called_once_with(output)
                    download.assert_not_called()
                self.assertEqual(json.loads(manifest.read_text()), original)

    def test_secondary_hash_success_changes_only_selected_pin(self):
        for package, field in (("officecli", "skillHash"), ("sem", "licenseHash")):
            with self.subTest(package=package), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                manifest = root / "release-pins.json"
                manifest.write_text(json.dumps({package: {"version": "1.0.0", "hash": "old"}, "other": {"version": "7"}}))
                asset = "officecli-mac-arm64" if package == "officecli" else "sem-darwin-arm64.tar.gz"
                release = {"tag_name": "v1.2.3", "assets": [{"name": asset, "browser_download_url": "url"}]}
                with (
                    patch.object(updater, "__file__", str(root / "scripts/updates/update-fixed-release.py")),
                    patch("sys.argv", ["updater", package]),
                    patch.object(updater, "github_json", return_value=release),
                    patch.object(updater, "prefetch_file", side_effect=[{"hash": "new"}, {"hash": "secondary"}]) as fetch,
                ):
                    updater.main()
                self.assertEqual(json.loads(manifest.read_text()), {
                    package: {"version": "1.2.3", "hash": "new", field: "secondary"},
                    "other": {"version": "7"},
                })
                self.assertIn("/v1.2.3/", fetch.call_args_list[1].args[0])

    def test_secondary_hash_failure_leaves_manifest_unchanged(self):
        for package in ("officecli", "sem"):
            with self.subTest(package=package), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                manifest = root / "release-pins.json"
                original = {package: {"version": "1.0.0", "hash": "old"}, "other": {"version": "7"}}
                manifest.write_text(json.dumps(original))
                asset = "officecli-mac-arm64" if package == "officecli" else "sem-darwin-arm64.tar.gz"
                release = {"tag_name": "v1.2.3", "assets": [{"name": asset, "browser_download_url": "url"}]}
                with (
                    patch.object(updater, "__file__", str(root / "scripts/updates/update-fixed-release.py")),
                    patch("sys.argv", ["updater", package]),
                    patch.object(updater, "github_json", return_value=release),
                    patch.object(updater, "prefetch_file", side_effect=[{"hash": "new"}, RuntimeError("secondary fetch failed")]),
                    self.assertRaisesRegex(RuntimeError, "secondary fetch failed"),
                ):
                    updater.main()
                self.assertEqual(json.loads(manifest.read_text()), original)


if __name__ == "__main__":
    unittest.main()
