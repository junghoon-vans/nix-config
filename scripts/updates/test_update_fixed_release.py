import importlib.util
import subprocess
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


if __name__ == "__main__":
    unittest.main()
