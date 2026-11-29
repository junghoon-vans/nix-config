import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

import apm_lock


class APMReleaseLockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "skills/local-skill").mkdir(parents=True)
        self.manifest = b"name: updater-regression\nversion: 1.0.0\n"
        (self.root / "apm.yml").write_bytes(self.manifest)
        (self.root / "skills/local-skill/SKILL.md").write_text("authored locally\n")
        self.remote = {
            "repo_url": "example/remote",
            "name": "remote-skill",
            "resolved_commit": "a" * 40,
            "resolved_ref": "v1.0.0",
            "exec_status": "deployed",
            "deployed_file_hashes": {
                ".agents/skills/remote-skill/SKILL.md": "sha256:remote-old"
            },
        }
        self.local_path = ".agents/skills/local-skill/SKILL.md"
        self.local_row = {
            "value": self.local_path,
            "owners": ["."],
            "content_hash": "sha256:local-attestation",
        }
        self.remote_row = {
            "value": ".agents/skills/remote-skill/SKILL.md",
            "owners": ["remote-skill"],
            "content_hash": "sha256:remote-old",
        }
        self.original_lock = {
            "lockfile_version": "1",
            "apm_version": "0.35.1",
            "dependencies": [self.remote.copy()],
            "local_deployed_file_hashes": {self.local_path: "sha256:local-attestation"},
            "deployments": [self.remote_row.copy(), self.local_row.copy()],
        }
        self.write_lock(self.original_lock)

    def write_lock(self, lock):
        (self.root / "apm.lock.yaml").write_text(yaml.safe_dump(lock, sort_keys=False))

    def fake_apm(
        self, *, changed_commit=False, installed_version="0.36.0",
        preserve_producer=False, version_output=None,
        drift_on_install=False, drift_local=False, drift_approval=False,
    ):
        commands = []

        def run(command, *, cwd, env, check, capture_output=False, text=False):
            commands.append((command, cwd, env, check))
            if command[1] == "--version":
                self.assertTrue(capture_output)
                self.assertTrue(text)
                return SimpleNamespace(
                    returncode=0,
                    stdout=version_output if version_output is not None else (
                        f"Agent Package Manager (APM) CLI version {installed_version} (123abcd)\n"
                    ),
                )
            lock_path = Path(cwd) / "apm.lock.yaml"
            lock = yaml.safe_load(lock_path.read_text())
            if command[1] == "lock":
                if not preserve_producer:
                    lock["apm_version"] = installed_version
                if changed_commit:
                    lock["dependencies"][0]["resolved_commit"] = "b" * 40
            else:
                expected = ["/selected/apm", "install", "--no-frozen", "--global",
                            "--target", "agent-skills", "--only", "apm", "--trust-bin"]
                self.assertEqual(command, expected)
                if drift_approval:
                    lock["dependencies"][0]["exec_status"] = "gated_pending_approval"
                if drift_on_install:
                    lock["dependencies"][0]["resolved_commit"] = "b" * 40
                lock["dependencies"][0]["deployed_file_hashes"][
                    ".agents/skills/remote-skill/LICENSE"
                ] = "sha256:new-license"
                if drift_local:
                    lock["local_deployed_file_hashes"][self.local_path] = "sha256:changed-local"
                lock["deployments"] = [
                    self.remote_row | {"content_hash": "sha256:new-remote"},
                    self.local_row,
                ]
            lock_path.write_text(yaml.safe_dump(lock, sort_keys=False))
            return SimpleNamespace(returncode=0)

        return commands, run

    def test_cli_only_refresh_uses_global_lock_without_moving_dependency_commits(self):
        commands, fake_run = self.fake_apm()
        with patch.object(apm_lock.subprocess, "run", side_effect=fake_run):
            apm_lock.regenerate_lock(
                self.root,
                "/selected/apm",
                update_dependencies=False,
                expected_apm_version="0.36.0",
            )

        self.assertEqual([command for command, *_ in commands], [
            ["/selected/apm", "--version"],
            ["/selected/apm", "lock"],
            ["/selected/apm", "install", "--no-frozen", "--global", "--target",
             "agent-skills", "--only", "apm", "--trust-bin"],
        ])
        self.assertTrue(all(Path(cwd).name == ".apm" for _, cwd, *_ in commands))
        self.assertTrue(all(Path(env["HOME"]) == Path(cwd).parent for _, cwd, env, _ in commands))
        lock = yaml.safe_load((self.root / "apm.lock.yaml").read_text())
        remote, = lock["dependencies"]
        self.assertEqual(lock["apm_version"], "0.36.0")
        self.assertEqual(remote["resolved_commit"], "a" * 40)
        self.assertEqual(remote["exec_status"], "deployed")
        self.assertEqual(
            remote["deployed_file_hashes"][".agents/skills/remote-skill/LICENSE"],
            "sha256:new-license",
        )
        self.assertEqual(lock["local_deployed_file_hashes"], self.original_lock["local_deployed_file_hashes"])
        self.assertIn(self.local_row, lock["deployments"])
        self.assertIn(
            self.remote_row | {"content_hash": "sha256:new-remote"},
            lock["deployments"],
        )
        self.assertEqual((self.root / "apm.yml").read_bytes(), self.manifest)
        self.assertEqual(
            (self.root / "skills/local-skill/SKILL.md").read_text(), "authored locally\n"
        )

    def test_tagged_refresh_resolves_updates_and_materializes_in_global_scope(self):
        commands, fake_run = self.fake_apm(changed_commit=True)
        with patch.object(apm_lock.subprocess, "run", side_effect=fake_run):
            apm_lock.regenerate_lock(self.root, "/selected/apm")

        self.assertEqual([command for command, *_ in commands], [
            ["/selected/apm", "lock", "--update"],
            ["/selected/apm", "install", "--no-frozen", "--global", "--target",
             "agent-skills", "--only", "apm", "--trust-bin"],
        ])
        lock = yaml.safe_load((self.root / "apm.lock.yaml").read_text())
        self.assertEqual(lock["dependencies"][0]["resolved_commit"], "b" * 40)
        self.assertEqual(lock["dependencies"][0]["exec_status"], "deployed")
        self.assertEqual(lock["local_deployed_file_hashes"], self.original_lock["local_deployed_file_hashes"])
        self.assertIn(self.local_row, lock["deployments"])

    def test_cli_only_refresh_refuses_dependency_commit_drift_without_publishing(self):
        before = (self.root / "apm.lock.yaml").read_bytes()
        commands, fake_run = self.fake_apm(changed_commit=True)
        with patch.object(apm_lock.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "changed dependency commit"):
                apm_lock.regenerate_lock(
                    self.root,
                    "/selected/apm",
                    update_dependencies=False,
                    expected_apm_version="0.36.0",
                )
        self.assertEqual(len(commands), 2)
        self.assertEqual((self.root / "apm.lock.yaml").read_bytes(), before)

    def test_cli_only_refresh_requires_the_selected_apm_version(self):
        before = (self.root / "apm.lock.yaml").read_bytes()
        commands, fake_run = self.fake_apm(installed_version="0.37.0")
        with patch.object(apm_lock.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "expected 0.36.0"):
                apm_lock.regenerate_lock(
                    self.root,
                    "/selected/apm",
                    update_dependencies=False,
                    expected_apm_version="0.36.0",
                )
        self.assertEqual(len(commands), 1)
        self.assertEqual((self.root / "apm.lock.yaml").read_bytes(), before)

    def test_cli_upgrade_preserves_older_lock_producer_and_refreshes_hashes(self):
        _, fake_run = self.fake_apm(
            installed_version="0.36.1", preserve_producer=True,
        )
        with patch.object(apm_lock.subprocess, "run", side_effect=fake_run):
            apm_lock.regenerate_lock(
                self.root, "/selected/apm",
                update_dependencies=False, expected_apm_version="0.36.1",
            )
        lock = yaml.safe_load((self.root / "apm.lock.yaml").read_text())
        self.assertEqual(lock["apm_version"], self.original_lock["apm_version"])
        self.assertEqual(lock["dependencies"][0]["resolved_commit"], "a" * 40)
        self.assertEqual(lock["dependencies"][0]["exec_status"], "deployed")
        self.assertIn(
            self.remote_row | {"content_hash": "sha256:new-remote"},
            lock["deployments"],
        )
        self.assertEqual(lock["local_deployed_file_hashes"], self.original_lock["local_deployed_file_hashes"])
        self.assertIn(self.local_row, lock["deployments"])

    def test_cli_only_refresh_rejects_unrecognized_version_output(self):
        before = (self.root / "apm.lock.yaml").read_bytes()
        commands, fake_run = self.fake_apm(version_output="0.36.0\n")
        with patch.object(apm_lock.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "APM executable reports"):
                apm_lock.regenerate_lock(
                    self.root, "/selected/apm",
                    update_dependencies=False, expected_apm_version="0.36.0",
                )
        self.assertEqual(len(commands), 1)
        self.assertEqual((self.root / "apm.lock.yaml").read_bytes(), before)

    def test_cli_only_refresh_rejects_install_commit_drift_without_publishing(self):
        before = (self.root / "apm.lock.yaml").read_bytes()
        _, fake_run = self.fake_apm(preserve_producer=True, drift_on_install=True)
        with patch.object(apm_lock.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "changed dependency commit"):
                apm_lock.regenerate_lock(
                    self.root, "/selected/apm",
                    update_dependencies=False, expected_apm_version="0.36.0",
                )
        self.assertEqual((self.root / "apm.lock.yaml").read_bytes(), before)

    def test_regeneration_refuses_changed_authored_payload_or_approval(self):
        before = (self.root / "apm.lock.yaml").read_bytes()
        for flag, error in (("drift_local", "authored content"), ("drift_approval", "executable approval")):
            with self.subTest(flag=flag):
                _, fake_run = self.fake_apm(**{flag: True})
                with patch.object(apm_lock.subprocess, "run", side_effect=fake_run):
                    with self.assertRaisesRegex(ValueError, error):
                        apm_lock.regenerate_lock(self.root, "/selected/apm")
                self.assertEqual((self.root / "apm.lock.yaml").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
