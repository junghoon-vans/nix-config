import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECK = Path(__file__).resolve().with_name("check-darwin-release-refs.py")


class DarwinReleaseRefsTests(unittest.TestCase):
    def check_refs(self, darwin_ref):
        refs = {"nixpkgs": "nixos-30.11", "nix-darwin": darwin_ref, "home-manager": "release-30.11"}
        inputs = {name: f"{name}_2" for name in refs}
        nodes = {inputs[name]: {"original": {"ref": ref}} for name, ref in refs.items()}
        nodes["root"] = {"inputs": inputs}
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "flake.lock").write_text(json.dumps({"root": "root", "nodes": nodes}))
            return subprocess.run([sys.executable, "-B", CHECK], cwd=directory, capture_output=True, text=True)

    def test_accepts_matching_release_branches(self):
        result = self.check_refs("nix-darwin-30.11")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_a_different_release(self):
        result = self.check_refs("nix-darwin-31.05")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("nix-darwin 31.05", result.stderr)
        self.assertIn("nixpkgs 30.11", result.stderr)

    def test_rejects_tracking_master_with_stable_inputs(self):
        result = self.check_refs("master")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("got 'master'", result.stderr)
