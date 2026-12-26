#!/usr/bin/env python3
"""Exercise native Finder aliases without changing Dock or the real home directory."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("create-stack-aliases.js")
TERMINAL = "/System/Applications/Utilities/Terminal.app"


@unittest.skipUnless(sys.platform == "darwin", "Finder aliases require macOS")
class StackAliasTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="dock-alias-test-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.relative = "Library/Application Support/DockStacks/Development/Terminal.app"
        self.alias = self.home / self.relative

    def update(self, target=TERMINAL):
        return self.apply({self.relative: target}, {})

    def apply(self, aliases, retired):
        return subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", str(SCRIPT), str(self.home),
             json.dumps(aliases), json.dumps(retired)],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    def assert_terminal_alias(self):
        self.assert_native_alias(self.alias, TERMINAL)

    def assert_native_alias(self, path, target):
        source = """
ObjC.import("Foundation");
function run(argv) {
    var url = $.NSURL.fileURLWithPath(argv[0]);
    var alias = Ref();
    if (!url.getResourceValueForKeyError(alias, $.NSURLIsAliasFileKey, Ref())) {
        throw new Error("Cannot read alias metadata");
    }
    var target = $.NSURL.URLByResolvingAliasFileAtURLOptionsError(
        url, $.NSURLBookmarkResolutionWithoutUI, Ref()
    );
    return JSON.stringify({alias: ObjC.unwrap(alias[0]), target: ObjC.unwrap(target.path)});
}
"""
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", source, str(path)],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(json.loads(result.stdout), {"alias": True, "target": target})
        self.assertFalse(path.is_symlink())

    def test_repeat_activation_does_not_rewrite_existing_alias(self):
        self.assertEqual(self.update(), "changed")
        os.utime(self.alias, (946684800, 946684800))
        modified = self.alias.stat().st_mtime_ns
        self.assertEqual(self.update(), "unchanged")
        self.assertEqual(self.alias.stat().st_mtime_ns, modified)
        self.assert_terminal_alias()
        self.assertEqual(list(self.alias.parent.glob("*.pre-nix.*")), [])

    def test_collisions_are_preserved_before_alias_creation(self):
        for collision in ("file", "broken-symlink"):
            with self.subTest(collision=collision):
                self.alias.parent.mkdir(parents=True, exist_ok=True)
                if collision == "file":
                    self.alias.write_text("user-owned content")
                else:
                    self.alias.symlink_to(self.home / "missing-store-link")
                self.assertEqual(self.update(), "changed")
                self.assert_terminal_alias()
                backup, = self.alias.parent.glob("*.pre-nix.*")
                if collision == "file":
                    self.assertEqual(backup.read_text(), "user-owned content")
                else:
                    self.assertTrue(backup.is_symlink())
                    self.assertEqual(backup.readlink(), self.home / "missing-store-link")
                self.alias.unlink()
                backup.unlink()

    def test_missing_application_does_not_replace_existing_item(self):
        self.alias.parent.mkdir(parents=True)
        self.alias.write_text("keep this shortcut")
        self.assertEqual(self.update(str(self.home / "not-installed.app")), "unchanged")
        self.assertEqual(self.alias.read_text(), "keep this shortcut")
        self.assertEqual(list(self.alias.parent.glob("*.pre-nix.*")), [])

    def test_replaces_retired_terminal_alias_with_zed(self):
        self.update()
        zed = self.home.resolve() / "Zed.app"
        zed.mkdir()
        zed_relative = str(Path(self.relative).with_name(zed.name))

        for expected in ("changed", "unchanged"):
            self.assertEqual(self.apply({zed_relative: str(zed)}, {self.relative: TERMINAL}), expected)
            self.assertFalse(self.alias.exists())
            self.assert_native_alias(self.home / zed_relative, str(zed))
        self.assertEqual(list(self.alias.parent.glob("*.pre-nix.*")), [])

    def test_removal_alone_reports_a_change(self):
        self.update()
        self.assertEqual(self.apply({}, {self.relative: TERMINAL}), "changed")
        self.assertFalse(self.alias.exists())
        self.assertEqual(self.apply({}, {self.relative: TERMINAL}), "unchanged")

    def test_retired_path_preserves_items_that_are_not_a_matching_alias(self):
        self.alias.parent.mkdir(parents=True)
        self.alias.write_text("user-owned content")
        self.assertEqual(self.apply({}, {self.relative: TERMINAL}), "unchanged")
        self.assertEqual(self.alias.read_text(), "user-owned content")

        self.alias.unlink()
        self.alias.symlink_to(TERMINAL)
        self.assertEqual(self.apply({}, {self.relative: TERMINAL}), "unchanged")
        self.assertEqual(self.alias.readlink(), Path(TERMINAL))

        self.alias.unlink()
        target = "/System/Applications"
        self.update(target)
        self.assertEqual(self.apply({}, {self.relative: TERMINAL}), "unchanged")
        self.assert_native_alias(self.alias, target)


if __name__ == "__main__":
    unittest.main()
