import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("update_flake_sources", Path(__file__).with_name("update-flake-sources.py"))
updater = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(updater)

FLAKE = '''
  nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  nix-darwin.url = "github:nix-darwin/nix-darwin/nix-darwin-26.11";
  home-manager.url = "github:nix-community/home-manager/release-26.11";
  nix-homebrew.inputs.brew-src.url = "github:Homebrew/brew/7.0.15";
  protobuf36 = {
    url = "github:protocolbuffers/protobuf/v37.1";
    flake = false;
  };
'''
REV = "a" * 40
NEXT = "b" * 40
HASH = "sha256-" + "A" * 43 + "="
NEW_HASH = "sha256-" + "B" * 43 + "="
UNSLOP = f'''unslopUiSource = pkgs.fetchFromGitHub {{
  owner = "heydamir";
  repo = "unslop";
  rev = "{REV}";
  hash = "{HASH}";
}};
'''


def release(tag, **overrides):
    return {"tag_name": tag, "draft": False, "prerelease": False, **overrides}


class ReleaseTests(unittest.TestCase):
    def test_updates_only_newer_stable_versions(self):
        for lane, tag, expected, lock in [("brew", "7.1.0", "brew/7.1.0", "nix-homebrew/brew-src"),
                                          ("protobuf", "v38.0", "protobuf/v38.0", "protobuf36")]:
            with self.subTest(lane=lane):
                result, inputs = updater.update_release(FLAKE, lane, lambda _: release(tag))
                self.assertIn(expected, result)
                self.assertEqual(inputs, [lock])
        for lane, tag in [("brew", "6.9.9"), ("protobuf", "v36.0")]:
            self.assertEqual(updater.update_release(FLAKE, lane, lambda _: release(tag)), (FLAKE, []))

    def test_ambiguous_declarations_and_prereleases_fail(self):
        with self.assertRaises(ValueError):
            updater.update_release(FLAKE * 2, "brew", lambda _: release("8.0.0"))
        with self.assertRaises(ValueError):
            updater.update_release(FLAKE, "protobuf", lambda _: release("v38.0", prerelease=True))
        with self.assertRaises(ValueError):
            updater.update_release(FLAKE, "protobuf", lambda _: release("v38.0-rc1"))

    def test_lock_update_targets_only_selected_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "flake.nix").write_text(FLAKE)
            (root / "flake.lock").write_text("original lock")
            with patch.object(updater.subprocess, "run") as run:
                self.assertTrue(updater.update("brew", root, api=lambda _: release("7.1.0")))
            run.assert_called_once_with(["nix", "flake", "update", "nix-homebrew/brew-src"], cwd=root, check=True)
            self.assertIn('brew/7.1.0', (root / 'flake.nix').read_text())

    def test_failed_lock_update_restores_both_files_for_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flake = root / "flake.nix"
            lock = root / "flake.lock"
            flake.write_text(FLAKE)
            lock.write_text("original lock")
            api = lambda _: release("7.1.0")

            def fail(command, **_):
                lock.write_text("failed update lock")
                raise subprocess.CalledProcessError(1, command)

            with patch.object(updater.subprocess, "run", side_effect=fail):
                with self.assertRaises(subprocess.CalledProcessError):
                    updater.update("brew", root, api=api)
            self.assertEqual(flake.read_text(), FLAKE)
            self.assertEqual(lock.read_text(), "original lock")

            with patch.object(updater.subprocess, "run", side_effect=lambda *_args, **_kwargs: lock.write_text("updated lock")):
                self.assertTrue(updater.update("brew", root, api=api))
            self.assertIn("brew/7.1.0", flake.read_text())
            self.assertEqual(lock.read_text(), "updated lock")


class ChannelTests(unittest.TestCase):
    def test_updates_only_after_all_three_branches_exist(self):
        available = {repo: {prefix + "27.05", prefix + "26.11"} for repo, prefix in updater.CHANNELS.values()}
        missing = "nix-community/home-manager"
        available[missing].remove("release-27.05")
        self.assertEqual(updater.update_channels(FLAKE, available.__getitem__), (FLAKE, []))
        available[missing].add("release-27.05")
        result, inputs = updater.update_channels(FLAKE, available.__getitem__)
        self.assertEqual(result.count("27.05"), 3)
        self.assertEqual(inputs, ["nixpkgs", "nix-darwin", "home-manager"])

    def test_refuses_misalignment_and_never_downgrades(self):
        available = {repo: {prefix + "26.05"} for repo, prefix in updater.CHANNELS.values()}
        self.assertEqual(updater.update_channels(FLAKE, available.__getitem__), (FLAKE, []))
        with self.assertRaises(ValueError):
            updater.update_channels(FLAKE.replace("release-26.11", "release-26.05"), available.__getitem__)


class UnslopTests(unittest.TestCase):
    def api(self, status="ahead"):
        def get(path):
            if path == "repos/heydamir/unslop":
                return {"default_branch": "main"}
            if "/commits/" in path:
                return {"sha": NEXT}
            return {"status": status}
        return get

    def test_only_descendant_is_hashed_and_updated(self):
        calls = []
        def fetch(url):
            calls.append(url)
            return NEW_HASH, Path("/unused")
        text, changed = updater.update_unslop(UNSLOP, self.api(), fetch, False)
        self.assertTrue(changed)
        self.assertIn(NEXT, text)
        self.assertIn(NEW_HASH, text)
        self.assertEqual(calls, [f"https://github.com/heydamir/unslop/archive/{NEXT}.tar.gz"])
        self.assertEqual(updater.update_unslop(UNSLOP, self.api("behind"), fetch, False), (UNSLOP, False))
        with self.assertRaises(ValueError):
            updater.update_unslop(UNSLOP, self.api("diverged"), fetch, False)
        self.assertEqual(len(calls), 1)

    def test_check_does_not_fetch_and_ambiguous_pin_fails(self):
        with patch.object(updater, "prefetch", side_effect=AssertionError) as fetch:
            self.assertEqual(updater.update_unslop(UNSLOP, self.api(), fetch, True), (UNSLOP, True))
            with self.assertRaises(ValueError):
                updater.update_unslop(UNSLOP * 2, self.api(), fetch, False)


if __name__ == "__main__":
    unittest.main()
