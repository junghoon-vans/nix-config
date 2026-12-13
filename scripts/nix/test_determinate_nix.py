"""Exercise activation gating and the opt-in upgrade without touching the host."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "scripts/nix/determinate-nix.sh"


class DeterminateNixTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.sudo_log = root / "sudo.log"
        self.env = {
            **os.environ,
            "PATH": f"{root}:/usr/bin:/bin",
            "SUDO_LOG": str(self.sudo_log),
            "DAEMON_VERSION": "3.22.3",
        }
        commands = {
            "determinate-nixd": '''#!/bin/bash
printf 'Determinate Nixd client version: 9.0.0\n'
if [[ -f "$SUDO_LOG" ]]; then
  printf 'Determinate Nixd daemon version: %s\n' "$UPGRADED_VERSION"
else
  printf 'Determinate Nixd daemon version: %s\n' "$DAEMON_VERSION"
fi
''',
            "sudo": '''#!/bin/bash
printf '%s\n' "$*" >> "$SUDO_LOG"
exit "${UPGRADE_STATUS:-0}"
''',
        }
        for name, contents in commands.items():
            path = root / name
            path.write_text(contents)
            path.chmod(0o755)

    def run_command(self, *args, **env):
        return subprocess.run(args, cwd=ROOT, env=self.env | env, capture_output=True, text=True)

    def test_check_refuses_old_daemon_even_if_client_is_newer(self):
        result = self.run_command(GUARD, "check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("make nix-upgrade", result.stderr)
        self.assertFalse(self.sudo_log.exists())

    def test_installed_minimum_and_newer_versions_do_not_invoke_sudo(self):
        for version in ("3.24.5", "3.24.10", "3.100.0", "4.0.0"):
            with self.subTest(version=version):
                result = self.run_command(GUARD, "upgrade", DAEMON_VERSION=version)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.sudo_log.exists())

    def test_unrecognized_daemon_version_never_invokes_sudo(self):
        result = self.run_command(GUARD, "upgrade", DAEMON_VERSION="unavailable")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot determine", result.stderr)
        self.assertFalse(self.sudo_log.exists())

    def test_upgrade_checks_running_version_after_install(self):
        for version, expected in (("3.24.5", 0), ("3.22.3", 1)):
            with self.subTest(version=version):
                self.sudo_log.unlink(missing_ok=True)
                result = self.run_command(GUARD, "upgrade", UPGRADED_VERSION=version)
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual(
                    self.sudo_log.read_text(),
                    "/usr/local/bin/determinate-nixd upgrade --version v3.24.5\n",
                )

    def test_upgrade_failure_is_propagated(self):
        result = self.run_command(GUARD, "upgrade", UPGRADE_STATUS="7")
        self.assertEqual(result.returncode, 7)
