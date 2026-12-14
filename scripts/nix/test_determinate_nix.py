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
        # Intercept the installer path without putting determinate-nixd on PATH.
        bash_env = root / "bash-env"
        bash_env.write_text('''function /usr/local/bin/determinate-nixd {
  [[ "${DAEMON_MISSING:-0}" == 0 ]] || return 127
  printf 'Determinate Nixd client version: 9.0.0\\n'
  if [[ -f "$SUDO_LOG" ]]; then
    printf 'Determinate Nixd daemon version: %s\\n' "$UPGRADED_VERSION"
  else
    printf 'Determinate Nixd daemon version: %s\\n' "$DAEMON_VERSION"
  fi
}
''')
        self.env["BASH_ENV"] = str(bash_env)
        sudo = root / "sudo"
        sudo.write_text('''#!/bin/bash
printf '%s\n' "$*" >> "$SUDO_LOG"
exit "${UPGRADE_STATUS:-0}"
''')
        sudo.chmod(0o755)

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
        self.assertIn("Run: /usr/local/bin/determinate-nixd version", result.stderr)
        self.assertFalse(self.sudo_log.exists())

    def test_upgrade_without_determinate_nix_explains_prerequisite(self):
        result = self.run_command(GUARD, "upgrade", DAEMON_MISSING="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("requires an existing Determinate Nix installation", result.stderr)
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
