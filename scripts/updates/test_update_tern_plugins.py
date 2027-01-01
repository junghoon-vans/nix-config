import base64
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

SPEC = importlib.util.spec_from_file_location("update_tern_plugins", Path(__file__).with_name("update-tern-plugins.py"))
UPDATER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPDATER)

OLD, NEW = "a" * 40, "b" * 40
OLD_HASH, NEW_HASH = ("sha256-" + digit * 43 + "=" for digit in "AB")


class TernPluginUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.path = root / "plugins.json"
        self.release_pins = root / "release-pins.json"
        self.release_pins.write_text(json.dumps({"tern": {"version": "1.0.5"}}))
        self.local = {"source": "local", "directory": "Library/Application Support/Tern/plugins/local"}
        self.github = {"source": "github", "repository": "example/upstream", "revision": OLD,
                       "hash": OLD_HASH, "directory": "tern"}
        self.path.write_text(json.dumps({"local": self.local, "external": self.github}))
        self.original = self.path.read_bytes()
        self.source = root / "archive"
        (self.source / "tern").mkdir(parents=True)
        self.manifest = self.source / "tern/plugin.toml"
        self.manifest.write_text('schema = 1\nid = "external"\nwindow = "window.luau"\n')
        (self.source / "tern/window.luau").touch()
        self.release = {"tag_name": "v2.0.0", "draft": False, "prerelease": False}
        self.api = Mock(side_effect=[self.release, {"sha": NEW}, {"status": "ahead"},
                                     self.manifest_response(self.manifest.read_text())])
        self.fetch = Mock(return_value=(NEW_HASH, self.source))

    @staticmethod
    def manifest_response(text):
        return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}

    def update(self, **kwargs):
        return UPDATER.update(self.path, api=self.api, fetch=self.fetch,
                              release_pins=self.release_pins, **kwargs)

    def candidate_manifest(self, text):
        self.api.side_effect = [self.release, {"sha": NEW}, {"status": "ahead"},
                                self.manifest_response(text)]

    def test_updates_github_revision_and_hash_without_touching_local_plugin(self):
        self.assertTrue(self.update())
        self.assertEqual(json.loads(self.path.read_text()), {
            "local": self.local, "external": self.github | {"revision": NEW, "hash": NEW_HASH},
        })
        self.fetch.assert_called_once_with(f"https://github.com/example/upstream/archive/{NEW}.tar.gz")

    def test_dry_run_keeps_pins_unchanged(self):
        self.assertTrue(self.update(dry_run=True))
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_same_or_older_release_leaves_pins_unchanged_without_prefetch(self):
        for results in ([self.release, {"sha": OLD}], [self.release, {"sha": NEW}, {"status": "behind"}]):
            with self.subTest(results=results):
                self.api.side_effect = results
                self.assertFalse(self.update())
        self.fetch.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_divergent_release_fails_without_prefetch_or_pin_changes(self):
        self.api.side_effect = [self.release, {"sha": NEW}, {"status": "diverged"}]
        with self.assertRaisesRegex(ValueError, "diverged"):
            self.update()
        self.fetch.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_missing_plugin_entry_leaves_pins_unchanged(self):
        (self.source / "tern/window.luau").unlink()
        with self.assertRaisesRegex(ValueError, "missing or escaping.*window.luau"):
            self.update()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_check_probes_pinned_manifest_without_fetching_archive(self):
        self.assertTrue(self.update(check_only=True))
        self.fetch.assert_not_called()
        self.api.assert_any_call(f"repos/example/upstream/contents/tern/plugin.toml?ref={NEW}")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_incompatible_candidate_is_skipped_in_check_and_update(self):
        for check_only in (True, False):
            with self.subTest(check_only=check_only):
                self.candidate_manifest('schema = 1\nid = "external"\nmin_tern_version = "1.0.6"\n')
                self.assertFalse(self.update(check_only=check_only))
        self.fetch.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_equal_and_older_minimum_versions_are_eligible(self):
        for minimum in ("1.0.5", "1.0.4", "0.99.99", "1.0.5-rc.1"):
            with self.subTest(minimum=minimum):
                self.candidate_manifest(f'schema = 1\nid = "external"\nmin_tern_version = "{minimum}"\n')
                self.assertTrue(self.update(check_only=True))
        self.fetch.assert_not_called()

    def test_invalid_minimum_and_runtime_versions_fail_closed(self):
        for minimum in ("1.2", "v1.0.5", "1.0.5-01", "1.0.5+"):
            with self.subTest(minimum=minimum):
                self.candidate_manifest(f'schema = 1\nid = "external"\nmin_tern_version = "{minimum}"\n')
                with self.assertRaisesRegex(ValueError, "invalid Tern version"):
                    self.update(check_only=True)
        self.candidate_manifest('schema = 1\nid = "external"\nmin_tern_version = 123\n')
        with self.assertRaisesRegex(ValueError, "invalid Tern version"):
            self.update()
        self.release_pins.write_text('{"tern": {"version": "bad"}}')
        with self.assertRaisesRegex(ValueError, "invalid Tern version"):
            self.update()
        self.fetch.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_archive_manifest_is_checked_independently(self):
        self.manifest.write_text('schema = 1\nid = "external"\nmin_tern_version = "2.0.0"\n')
        self.assertFalse(self.update())
        self.fetch.assert_called_once()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_incompatible_plugin_does_not_block_compatible_plugin(self):
        other = self.github | {"repository": "example/other"}
        self.path.write_text(json.dumps({"external": self.github, "other": other}))
        self.manifest.write_text('schema = 1\nid = "other"\n')
        self.api.side_effect = [
            self.release, {"sha": NEW}, {"status": "ahead"},
            self.manifest_response('schema = 1\nid = "external"\nmin_tern_version = "2.0.0"\n'),
            self.release, {"sha": NEW}, {"status": "ahead"},
            self.manifest_response('schema = 1\nid = "other"\n'),
        ]
        self.assertTrue(self.update())
        pins = json.loads(self.path.read_text())
        self.assertEqual(pins["external"], self.github)
        self.assertEqual(pins["other"], other | {"revision": NEW, "hash": NEW_HASH})
        self.fetch.assert_called_once()

    def test_semver_prerelease_precedence(self):
        self.assertLess(UPDATER.version("1.0.5-rc.2"), UPDATER.version("1.0.5-rc.10"))
        self.assertLess(UPDATER.version("1.0.5-rc.10"), UPDATER.version("1.0.5"))
        self.assertEqual(UPDATER.version("1.0.5+one"), UPDATER.version("1.0.5+two"))

    def test_prerelease_fails_without_prefetch_or_pin_changes(self):
        self.release["prerelease"] = True
        with self.assertRaisesRegex(ValueError, "published stable release"):
            self.update()
        self.fetch.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)
