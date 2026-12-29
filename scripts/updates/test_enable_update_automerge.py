import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


HELPER = Path(__file__).with_name("enable-update-automerge.py")
HEAD = "a" * 40
REPO = "junghoon-vans/nix-config"
PR = {
    "node_id": "PR_fixture", "state": "open", "draft": False, "merged": False,
    "user": {"login": "nix-config-dependabot[bot]", "type": "Bot"},
    "base": {"ref": "main", "repo": {"full_name": REPO}},
    "head": {"ref": "automation/update-omp", "sha": HEAD,
             "repo": {"full_name": REPO}},
    "changed_files": 1, "auto_merge": None,
    "labels": [],
    "mergeable_state": "clean",
}
# A subprocess fixture at the gh API boundary. It never contacts GitHub.
MOCK_GH = '''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import sys

args = sys.argv[1:]
fixture = json.loads(Path(os.environ["GH_AUTOMERGE_FIXTURE"]).read_text())
pr = fixture["pr"]
if fixture.get("local_head"):
    pr["head"]["sha"] = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
mutation_log = Path(os.environ["GH_MUTATION_LOG"])
if "graphql" in args:
    query = next(arg[6:] for arg in args if arg.startswith("query="))
    if query.startswith("mutation"):
        with mutation_log.open("a") as output:
            output.write(json.dumps(args) + "\\n")
        if fixture.get("mutation_failure"):
            print("simulated schema/permission/head mismatch rejection", file=sys.stderr)
            sys.exit(42)
        if fixture.get("graphql_errors"):
            print(json.dumps({"errors": [{"message": "head changed"}], "data": None}))
            sys.exit(0)
        if "disablePullRequestAutoMerge" in query:
            if fixture.get("disable_failure"):
                sys.exit(44)
            Path(str(mutation_log) + ".disabled").write_text("disabled")
            print(json.dumps({"data": {"disablePullRequestAutoMerge": {
                "pullRequest": {"id": pr["node_id"]}}}}))
            sys.exit(0)
        result = {"id": pr["node_id"], "headRefOid": pr["head"]["sha"],
                  "autoMergeRequest": {"mergeMethod": "SQUASH"}}
        if fixture.get("bad_response"):
            result["headRefOid"] = "b" * 40
        response = {"data": {"enablePullRequestAutoMerge": {"pullRequest": result}}}
    else:
        fields = [] if fixture.get("missing_expected_head") else [
            {"name": "expectedHeadOid", "type": {"name": "GitObjectID", "kind": "SCALAR"}}
        ]
        response = {"data": {"__type": {"inputFields": fields}}}
elif any("/files?" in arg for arg in args):
    response = fixture["pages"]
else:
    if fixture.get("read_failure"):
        sys.exit(43)
    if fixture.get("head_race"):
        counter = Path(os.environ["GH_AUTOMERGE_FIXTURE"] + ".reads")
        if counter.exists():
            pr["head"]["sha"] = "b" * 40
        counter.write_text("read")
    counter = Path(os.environ["GH_AUTOMERGE_FIXTURE"] + ".label-reads")
    reads = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(reads))
    if reads >= fixture.get("hold_after_read", 999):
        pr["labels"] = [{"name": "ci-repair/manual-review"}]
    if mutation_log.exists() and not fixture.get("bad_readback"):
        pr["auto_merge"] = {"merge_method": "squash"}
    if Path(str(mutation_log) + ".disabled").exists():
        pr["auto_merge"] = None
    response = pr
print(json.dumps(response))
'''


class EnableUpdateAutomergeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        gh = self.root / "gh"
        gh.write_text(MOCK_GH)
        gh.chmod(0o755)
        self.fixture_path = self.root / "fixture.json"
        self.log = self.root / "mutations.jsonl"
        self.fixture = {
            "pr": copy.deepcopy(PR),
            "pages": [[{"filename": "release-pins.json", "status": "modified"}]],
        }

    def run_helper(self, branch=None, head=HEAD):
        self.fixture_path.write_text(json.dumps(self.fixture))
        env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"],
                   GH_AUTOMERGE_FIXTURE=str(self.fixture_path), GH_MUTATION_LOG=str(self.log))
        return subprocess.run(
            ["python3", "-B", str(HELPER), "--number", "7", "--branch",
             branch or self.fixture["pr"]["head"]["ref"], "--head", head],
            env=env, text=True, capture_output=True,
        )

    def assert_refused(self, **kwargs):
        result = self.run_helper(**kwargs)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("Auto-merge refused", result.stderr)
        self.assertFalse(self.log.exists(), result.stderr)

    def test_all_real_updaters_enable_only_exact_head_squash(self):
        cases = {
            "homebrew": ["flake.lock"],
            "apm": ["release-pins.json", "apm.lock.yaml"],
            "bun": ["release-pins.json"], "gnomcp": ["release-pins.json"],
            "omp": ["release-pins.json"],
            "gno": ["modules/languages/gno.nix"],
            "apm-skills": ["apm.yml", "apm.lock.yaml", "docs/skills.md"],
        }
        for updater, paths in cases.items():
            with self.subTest(updater=updater):
                self.fixture["pr"]["head"]["ref"] = f"automation/update-{updater}"
                self.fixture["pr"]["changed_files"] = len(paths)
                # Separate pages prove the full returned file set is considered.
                self.fixture["pages"] = [[{"filename": path, "status": "modified"}] for path in paths]
                result = self.run_helper()
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = [json.loads(line) for line in self.log.read_text().splitlines()]
                self.assertEqual(len(calls), 1)
                query = next(arg for arg in calls[0] if arg.startswith("query="))
                self.assertIn("enablePullRequestAutoMerge", query)
                self.assertIn("expectedHeadOid: $head", query)
                self.assertIn("mergeMethod: SQUASH", query)
                self.assertNotIn("mergePullRequest", query)
                self.assertIn(f"head={HEAD}", calls[0])
                self.log.unlink()

    def test_gno_update_with_unrelated_file_never_mutates(self):
        paths = ["modules/languages/gno.nix", "release-pins.json"]
        self.fixture["pr"]["head"]["ref"] = "automation/update-gno"
        self.fixture["pr"]["changed_files"] = len(paths)
        self.fixture["pages"] = [[{"filename": path, "status": "modified"} for path in paths]]

        self.assert_refused()

    def test_untrusted_identity_state_repository_and_head_never_mutate(self):
        cases = [
            ("user", "login", "dependabot[bot]"), ("user", "login", "human"),
            ("user", "type", "User"), ("base", "ref", "other"),
            ("base", "repo", {"full_name": "attacker/nix-config"}),
            ("head", "repo", {"full_name": "attacker/nix-config"}),
            ("head", "repo", None), ("head", "sha", "b" * 40),
        ]
        for section, key, value in cases:
            with self.subTest(section=section, key=key, value=value):
                self.fixture["pr"] = copy.deepcopy(PR)
                self.fixture["pr"][section][key] = value
                self.assert_refused()
        for key, value in [("draft", True), ("state", "closed"), ("merged", True)]:
            with self.subTest(key=key):
                self.fixture["pr"] = copy.deepcopy(PR)
                self.fixture["pr"][key] = value
                self.assert_refused()

    def test_unknown_or_mismatched_branch_and_invalid_head_never_mutate(self):
        for branch in ["automation/update-omp-extra", "dependabot/npm/x", "automation/update-homebrew"]:
            with self.subTest(branch=branch):
                self.assert_refused(branch=branch)
        self.assert_refused(head="not-a-sha")

    def test_out_of_scope_empty_incomplete_and_non_modified_files_never_mutate(self):
        cases = [
            [], [{"filename": "flake.lock", "status": "modified"}],
            [{"filename": ".github/workflows/validate.yml", "status": "modified"}],
            [{"filename": "release-pins.json", "status": "removed"}],
            [{"filename": "release-pins.json", "status": "added"}],
            [{"filename": "release-pins.json", "status": "renamed", "previous_filename": "evil"}],
            [{"filename": "release-pins.json", "status": "modified"},
             {"filename": "evil", "status": "modified"}],
        ]
        for files in cases:
            with self.subTest(files=files):
                self.fixture["pages"] = [files]
                self.assert_refused()
        self.fixture["pages"] = [[{"filename": "release-pins.json", "status": "modified"}]]
        self.fixture["pr"]["changed_files"] = 2
        self.assert_refused()

    def test_missing_atomic_api_support_or_read_failure_never_mutates(self):
        for flag in ["missing_expected_head", "read_failure"]:
            with self.subTest(flag=flag):
                self.fixture[flag] = True
                self.assert_refused()
                del self.fixture[flag]

    def test_head_change_during_file_listing_never_mutates(self):
        self.fixture["head_race"] = True
        self.assert_refused()

    def test_manual_review_hold_refuses_even_if_already_enabled(self):
        for existing in (None, {"merge_method": "squash"}):
            with self.subTest(existing=existing):
                self.fixture["pr"]["labels"] = [{"name": "ci-repair/manual-review"}]
                self.fixture["pr"]["auto_merge"] = existing
                self.assert_refused()

    def test_hold_appearing_during_schema_lookup_refuses_enable(self):
        self.fixture["hold_after_read"] = 3
        self.assert_refused()

    def test_hold_appearing_after_enable_revokes_automerge(self):
        self.fixture["hold_after_read"] = 4
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ci-repair/manual-review", result.stderr)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(len(calls), 2)
        self.assertIn("disablePullRequestAutoMerge", " ".join(calls[1]))
        self.assertTrue(Path(str(self.log) + ".disabled").exists())

    def test_racing_hold_revocation_failure_is_not_reported_as_success(self):
        self.fixture.update(hold_after_read=4, disable_failure=True)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Auto-merge refused", result.stderr)
        self.assertNotIn("Enabled SQUASH", result.stdout)
        self.assertEqual(len(self.log.read_text().splitlines()), 2)

    def test_hold_labels_fail_closed_and_match_case_insensitively(self):
        for labels in (None, [{}], [{"name": "CI-Repair/Manual-Review"}]):
            with self.subTest(labels=labels):
                self.fixture["pr"]["labels"] = labels
                self.assert_refused()

    def test_existing_squash_is_idempotent_but_wrong_method_is_refused(self):
        self.fixture["pr"]["auto_merge"] = {"merge_method": "squash"}
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already enabled", result.stdout)
        self.assertFalse(self.log.exists())
        self.fixture["pr"]["auto_merge"] = {"merge_method": "merge"}
        self.assert_refused()

    def test_mutation_rejections_and_unconfirmed_results_never_fallback_or_retry(self):
        for flag in ["mutation_failure", "graphql_errors", "bad_response", "bad_readback"]:
            with self.subTest(flag=flag):
                self.fixture[flag] = True
                result = self.run_helper()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Auto-merge refused", result.stderr)
                self.assertEqual(len(self.log.read_text().splitlines()), 1)
                self.log.unlink()
                del self.fixture[flag]

    def test_retired_mcp_branch_cannot_enable_squash(self):
        branch = "automation/update-npm-mcps"
        self.fixture["pr"]["head"]["ref"] = branch
        self.fixture["pages"] = [[{"filename": "home/.omp/agent/mcp.json", "status": "modified"}]]
        self.assert_refused()


if __name__ == "__main__":
    unittest.main()
