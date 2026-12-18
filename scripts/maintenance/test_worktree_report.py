"""Exercise worktree decisions without using live sessions or a remote forge."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import importlib.util
import io
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("worktree_report", Path(__file__).with_name("worktree-report.py"))
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)
NOW = datetime(2026, 1, 20, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=14)
PATH = Path("/home/test/.paseo/worktrees/project/tree")


class WorktreeReportTest(unittest.TestCase):
    def test_paseo_checks_all_owned_terminals_and_requires_session_archive(self):
        workspace = {"cwd": str(PATH), "workspaceId": "paseo-1", "isolation": "worktree"}
        agent = {**workspace, "updatedAt": OLD.isoformat(), "archivedAt": None}
        terminal = {**workspace, "cwd": "/tmp"}
        self.assertIn("terminal", report.paseo_activity(PATH, ([workspace], [agent], [terminal]))[1])
        self.assertIn("not archived", report.paseo_activity(PATH, ([workspace], [agent], []))[1])
        agent["archivedAt"] = OLD.isoformat()
        newer = {**agent, "updatedAt": NOW.isoformat()}
        self.assertEqual(report.paseo_activity(PATH, ([workspace], [agent, newer], [])), (NOW, None))
        self.assertIn("unknown", report.paseo_activity(PATH, ([workspace], [], []))[1])
        self.assertIn("ownership", report.paseo_activity(PATH, ([], [agent], []))[1])

    def test_omp_requires_healthy_checkout_and_no_held_or_unknown_lease(self):
        rows = defaultdict(list, {PATH: [("session", OLD)]})
        self.assertIn("linked Git worktree", report.omp_session_activity(PATH, rows, set(), NOW)[1])
        for leases in ({"held": ["session"], "unknown": []}, {"held": [], "unknown": ["session"]}):
            with self.subTest(leases=leases), patch.object(report, "payload", return_value=leases):
                self.assertIn("lease", report.omp_session_activity(PATH, rows, {PATH}, NOW)[1])
        with patch.object(report, "payload", return_value={"held": [], "unknown": []}):
            self.assertEqual(report.omp_session_activity(PATH, rows, {PATH}, NOW), (OLD, None))
        rows[PATH].append((None, None))
        self.assertEqual(report.omp_session_activity(PATH, rows, {PATH}, NOW), (None, "OMP activity unknown"))

    def test_omp_broken_checkouts_and_task_sandboxes_are_not_eligible(self):
        with patch.object(report, "payload", return_value=[
            {"path": str(PATH), "kind": "pr-checkout"},
            {"path": "/tmp/broken", "kind": "pr-checkout", "orphanReason": "registration missing"},
            {"path": "/tmp/sandbox", "kind": "task-isolation"},
        ]):
            self.assertEqual(report.omp_managed(), {PATH})

    def test_omp_unindexed_session_prevents_clearance_without_reading_transcript(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            tree = home / ".omp/wt/tree"
            index = home / ".omp/agent/transcripts.db"
            bucket = index.parent / "sessions/-.omp-wt-tree"
            bucket.mkdir(parents=True)
            with sqlite3.connect(index) as db:
                db.execute("CREATE TABLE files (cwd TEXT, session_id TEXT, path TEXT)")
            file = bucket / "unindexed.jsonl"
            file.touch()
            self.assertEqual(report.omp_activity(index, home, [tree])[tree], [(None, None)])
            with sqlite3.connect(index) as db:
                db.execute("INSERT INTO files VALUES (?, ?, ?)", (str(tree), "session", str(file)))
            self.assertEqual(report.omp_activity(index, home, [tree])[tree][0][0], "session")

    def test_recent_worktree_is_held_before_git_probes(self):
        with patch.object(report, "registered", side_effect=AssertionError("unexpected Git probe")):
            decision = report.assess(PATH, (OLD + timedelta(seconds=1), None), NOW, {})
        self.assertEqual(decision.verdict, "HOLD")

    def test_real_linked_worktree_protects_local_files_and_lock(self):
        with tempfile.TemporaryDirectory() as root:
            repo = Path(root).resolve() / "repo"
            tree = repo.with_name("tree")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)

            def git(*args):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

            (repo / ".gitignore").write_text(".env\nnode_modules/\n")
            git("add", ".gitignore")
            git("-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-qm", "initial")
            git("worktree", "add", "-b", "topic", str(tree))
            self.assertTrue(report.registered(tree))
            self.assertEqual(report.status(tree), (None, []))
            (tree / ".env").touch()
            (tree / "node_modules").mkdir()
            (tree / "node_modules/dependency").touch()
            decision = report.assess(tree, (OLD, None), NOW, {})
            self.assertEqual(decision.verdict, "ARTIFACT REVIEW")
            self.assertIn("node_modules", decision.detail)
            self.assertTrue((tree / ".env").exists())
            (tree / "notes").touch()
            self.assertEqual(report.assess(tree, (OLD, None), NOW, {}).verdict, "HOLD")
            git("worktree", "lock", str(tree))
            self.assertFalse(report.registered(tree))
            git("worktree", "unlock", str(tree))
            with self.assertRaises(report.Unverified):
                report.apply_cleanup("OMP", tree, tree, None)
            self.assertTrue((tree / "notes").exists())
            (tree / "notes").unlink()
            report.apply_cleanup("OMP", tree, tree / "node_modules", None)
            self.assertTrue((tree / ".env").exists())
            (tree / ".env").unlink()
            report.apply_cleanup("OMP", tree, tree, None)
            self.assertFalse(tree.exists())
            self.assertTrue(repo.exists())

    def test_squash_delivery_requires_exact_head_and_no_open_pr(self):
        def result(stdout="", code=0):
            return subprocess.CompletedProcess([], code, stdout)

        merged = {"state": "MERGED", "mergedAt": OLD.isoformat(), "baseRefName": "main", "headRefOid": "head"}
        for prs, expected in (([merged], None), ([{**merged, "headRefOid": "old"}], "HEAD not merged"),
                              ([merged, {"state": "OPEN"}], "open pull request")):
            upstream = {"object": {"sha": "a" * 40}}
            with self.subTest(prs=prs), patch.object(report, "payload", side_effect=[prs, upstream]), patch.object(
                report, "git", side_effect=[result("topic"), result("git@github.com:org/repo.git"), result("head"), result(code=1)]
            ):
                reason = report.delivery(PATH, {"org/repo": "main"})
                if expected is None:
                    self.assertIsNone(reason)
                else:
                    self.assertIn(expected, reason)

    def test_manual_confirmation_cancels_or_rechecks_before_cleanup(self):
        candidate = report.Review(report.Decision("WORKTREE REVIEW", "safe to review"), OLD, None)
        reopened = report.Review(report.Decision("HOLD", "session still active"), NOW, None)

        class Terminal(io.StringIO):
            def isatty(self):
                return True

        with tempfile.TemporaryDirectory() as root:
            home = Path(root).resolve()
            tree = home / ".omp/wt/tree"
            tree.mkdir(parents=True)

            def run(answer, after):
                with (
                    patch.object(report.sys, "stdin", Terminal(answer + "\n")),
                    patch.object(report, "reviews", side_effect=[iter([("OMP", tree, candidate)]), iter([("OMP", tree, after)])]),
                    patch.object(report, "git", return_value=subprocess.CompletedProcess([], 0, "head")),
                    patch.object(report, "apply_cleanup") as action,
                    patch.object(report.sys, "stdout", io.StringIO()),
                ):
                    if answer == "yes" and after is reopened:
                        with self.assertRaisesRegex(report.Unverified, "state changed"):
                            report.clean(home, str(tree))
                    else:
                        report.clean(home, str(tree))
                    return action.call_args

            self.assertIsNone(run("no", candidate))
            self.assertIsNone(run("yes", reopened))
            self.assertEqual(run("yes", candidate).args, ("OMP", tree, tree, None))

    def test_noninteractive_cleanup_cannot_start(self):
        with patch.object(report.sys, "stdin", io.StringIO("yes\n")):
            with self.assertRaisesRegex(report.Unverified, "interactive terminal"):
                report.clean(Path("/tmp"), str(PATH))

    def test_symlink_checkout_and_sensitive_artifact_are_refused(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root).resolve()
            tree = home / ".omp/wt/tree"
            tree.parent.mkdir(parents=True)
            (home / "other").mkdir()
            tree.symlink_to(home / "other", target_is_directory=True)
            with self.assertRaisesRegex(report.Unverified, "real worktree"):
                report.select_worktree(home, str(tree))
            other = home / "other"
            (other / ".env.local").touch()
            with self.assertRaisesRegex(report.Unverified, "environment file"):
                report.inspect_artifact(other)

    def test_paseo_uses_native_archive_without_force_and_reports_retained_path(self):
        with tempfile.TemporaryDirectory() as root, patch.object(report, "command") as cli:
            tree = Path(root)
            with self.assertRaisesRegex(report.Unverified, "did not remove"):
                report.apply_cleanup("Paseo", tree, tree, "workspace")
            cli.assert_called_once_with("paseo", "workspace", "archive", "workspace", timeout=150)
