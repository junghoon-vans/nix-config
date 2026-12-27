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
        self.api = Mock(side_effect=[self.release, {"sha": NEW}, {"status": "ahead"}])
        self.fetch = Mock(return_value=(NEW_HASH, self.source))

    def update(self, **kwargs):
        return UPDATER.update(self.path, api=self.api, fetch=self.fetch, **kwargs)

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

    def test_prerelease_fails_without_prefetch_or_pin_changes(self):
        self.release["prerelease"] = True
        with self.assertRaisesRegex(ValueError, "published stable release"):
            self.update()
        self.fetch.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)
