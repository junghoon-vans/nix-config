import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


REPOSITORY = Path(__file__).resolve().parents[2]
DETECTOR = REPOSITORY / ".github/scripts/detect-nix-config-changes"
GATE = REPOSITORY / ".github/scripts/require-nix-validation"


class ConfigurationChangeDetection(unittest.TestCase):
    def test_classification(self):
        cases = [
            (["README.md", "docs/activation.md"], "static"),
            ([".github/mergify.yml", "renovate.json"], "static"),
            ([".github/mergify.yml", "flake.lock"], "darwin"),
            (["docs/apps.md"], "darwin"),
            (["release-pins.json"], "darwin"),
            (["scripts/updates/test_dependency_report.py"], "darwin"),
            (["scripts/validation/check.sh"], "darwin"),
            (["unknown-source"], "darwin"),
            ([], "darwin"),
        ]
        for paths, profile in cases:
            with self.subTest(paths=paths):
                self.check_paths(paths, profile)

    def test_model_support_runs_for_changed_model_inputs(self):
        cases = [
            ("home/.omp/agent/config.yml", "darwin"),
            ("scripts/updates/update-models.py", "darwin"),
            ("scripts/updates/codex_discovery.py", "darwin"),
            ("scripts/updates/test_model_workflow.py", "static"),
            (".github/scripts/require-nix-validation", "darwin"),
        ]
        for path, profile in cases:
            with self.subTest(path=path):
                self.check_paths([path], profile, model_support=True,
                                 updater_tests=path == "scripts/updates/test_model_workflow.py")

    def test_skill_inputs_keep_only_the_validation_they_need(self):
        cases = [
            (["apm.yml"], "apm"),
            (["apm.lock.yaml"], "apm"),
            (["apm.yml", "apm.lock.yaml", "docs/skills.md"], "apm"),
            (["docs/skills.md", "README.md"], "static"),
            (["skills/local/SKILL.md", "README.md"], "apm"),
            (["README.md", "skills/local/SKILL.md"], "apm"),
            (["skills/local/SKILL.md", "modules/languages/gno.nix"], "darwin"),
            (["scripts/security/scan-skills.py"], "darwin"),
        ]
        for paths, profile in cases:
            with self.subTest(paths=paths):
                self.check_paths(paths, profile, skill_validation=True)

    def test_updater_checks_stay_enabled_in_static_and_mixed_profiles(self):
        workflow = ".github/workflows/update-dependencies.yml"
        self.check_paths([workflow], "static", updater_tests=True)
        self.check_paths([workflow, "scripts/updates/open-update-pr.sh",
                          "scripts/updates/test_open_update_pr.py"], "static", updater_tests=True)
        self.check_paths([workflow, "apm.yml"], "apm", updater_tests=True, skill_validation=True)
        self.check_paths([workflow, "modules/languages/gno.nix"], "darwin", updater_tests=True)

    def test_independent_updaters_take_the_static_path(self):
        for paths in (
            [".github/workflows/update-logi-options.yml", ".github/workflows/update-dependencies.yml",
             "scripts/updates/report-update-results.py", "scripts/updates/test_update_results.py"],
            [".github/workflows/update-apm.yml", "scripts/updates/update-fixed-release.py"],
            [".github/workflows/update-gno.yml", "scripts/updates/update-gno.py"],
            [".github/workflows/update-tern-plugins.yml", "scripts/updates/update-tern-plugins.py",
             "scripts/updates/tern_manifest.py"],
            [".github/workflows/update-desktop-releases.yml", "scripts/updates/test_update_fixed_release.py"],
            [".github/workflows/update-flake-sources.yml", "scripts/updates/update-flake-sources.py",
             "scripts/updates/test_update_flake_sources.py"],
        ):
            with self.subTest(paths=paths):
                self.check_paths(paths, "static", updater_tests=True)

    def test_updater_deletion_does_not_require_a_mac(self):
        self.check_paths([".github/workflows/update-dependencies.yml"], "static",
                         delete=True, updater_tests=True)

    def test_updater_changes_keep_real_package_validation(self):
        self.check_paths([".github/workflows/update-logi-options.yml", "release-pins.json"],
                         "darwin", updater_tests=True)
        self.check_paths([".github/workflows/update-gno.yml", "flake.lock"],
                         "darwin", updater_tests=True)
        self.check_paths([".github/workflows/update-unknown.yml"], "darwin")

    def test_tagged_skill_regression_uses_apm_without_full_darwin(self):
        for path in (".github/workflows/update-apm-skills.yml",
                     "scripts/updates/update-tagged-skills.py",
                     "scripts/updates/test_update_tagged_skills.py"):
            with self.subTest(path=path):
                self.check_paths([path], "apm", updater_tests=True, apm_regression=True)
        self.check_paths(["scripts/updates/update-tagged-skills.py", "flake.lock"],
                         "darwin", updater_tests=True, apm_regression=True)

    def test_validation_workflow_changes_exercise_model_and_skill_checks(self):
        for path in (".github/workflows/validate.yml", "scripts/security/requirements.txt"):
            with self.subTest(path=path):
                self.check_paths([path], "darwin", model_support=True,
                                 skill_validation=True, scanner_changed=True)

    def test_scanner_pin_requires_runtime_verification_without_a_darwin_build(self):
        self.check_paths(["scripts/security/install-skillspector.sh"], "static", scanner_changed=True)

    def test_omp_pin_change_requires_model_support(self):
        self.check_paths(["release-pins.json"], "darwin", model_support=True, changed_pin="omp")

    def test_actionlint_pin_change_requires_workflow_lint(self):
        self.check_paths(["release-pins.json"], "darwin",
                         updater_tests=True, changed_pin="actionlint")

    def test_relocated_renovate_config_stays_static(self):
        self.check_paths(["renovate.json", ".github/renovate.json"], "static", rename=True)

    def test_deleted_skill_qualifies(self):
        self.check_paths(["skills/local/SKILL.md"], "apm", delete=True, skill_validation=True)

    def test_removed_merge_policy_qualifies_for_static_validation(self):
        self.check_paths([".github/mergify.yml"], "static", delete=True)

    def test_deleted_configuration_does_not_qualify(self):
        self.check_paths(["modules/languages/gno.nix"], "darwin", delete=True)

    def test_configuration_moved_into_skills_does_not_qualify(self):
        self.check_paths(["modules/languages/gno.nix", "skills/local/SKILL.md"], "darwin",
                         rename=True, skill_validation=True)

    def test_configuration_moved_into_docs_does_not_take_static_path(self):
        self.check_paths(["modules/languages/gno.nix", "docs/moved.md"], "darwin", rename=True)

    def check_paths(self, paths, profile, *, delete=False, rename=False, model_support=False,
                    skill_validation=False, updater_tests=False, apm_regression=False,
                    scanner_changed=False, changed_pin="apm"):
        with tempfile.TemporaryDirectory(prefix="configuration-ci-") as directory:
            root = Path(directory)
            environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            environment.update({
                "HOME": str(root),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "CI test",
                "GIT_AUTHOR_EMAIL": "ci@example.invalid",
                "GIT_COMMITTER_NAME": "CI test",
                "GIT_COMMITTER_EMAIL": "ci@example.invalid",
                "GITHUB_OUTPUT": str(root / "workflow-output"),
            })

            def git(*arguments):
                return subprocess.run(
                    ["git", *arguments], cwd=root, env=environment,
                    check=True, capture_output=True, text=True,
                ).stdout.strip()

            validator = root / "scripts/validation/check-release-pins.py"
            validator.parent.mkdir(parents=True)
            shutil.copyfile(REPOSITORY / "scripts/validation/check-release-pins.py", validator)
            pins = json.loads((REPOSITORY / "release-pins.json").read_text())
            (root / "release-pins.json").write_text(json.dumps(pins))
            if delete or rename:
                path = root / paths[0]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("Existing tracked content\n")
            git("init", "-q")
            git("add", ".")
            git("commit", "-qm", "Initial inputs")
            base = git("rev-parse", "HEAD")
            if delete:
                (root / paths[0]).unlink()
            elif rename:
                destination = root / paths[1]
                destination.parent.mkdir(parents=True, exist_ok=True)
                (root / paths[0]).rename(destination)
            else:
                for relative in paths:
                    path = root / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if relative == "release-pins.json":
                        pins[changed_pin]["version"] = "0.0.0"
                        path.write_text(json.dumps(pins))
                    else:
                        path.write_text("Changed tracked content\n")
            git("add", "-A")
            git("commit", "--allow-empty", "-qm", "Change tested paths")
            head = git("rev-parse", "HEAD")
            subprocess.run(
                ["bash", str(DETECTOR), base, head], cwd=root, env=environment,
                check=True, capture_output=True, text=True,
            )
            outputs = dict(line.split("=", 1) for line in (root / "workflow-output").read_text().splitlines())
            self.assertEqual(outputs, {
                "profile": profile,
                "model_support_required": str(model_support).lower(),
                "skill_validation_required": str(skill_validation).lower(),
                "updater_tests_required": str(updater_tests).lower(),
                "apm_regression_required": str(apm_regression).lower(),
                "skill_scanner_changed": str(scanner_changed).lower(),
            })


class RequiredValidationGate(unittest.TestCase):
    def test_skills_only_requires_successful_apm(self):
        for result in ("success", "failure", "cancelled", "skipped"):
            with self.subTest(result=result):
                self.check_gate(result == "success", APM_RESULT=result)

    def test_static_validation_does_not_require_a_mac_job(self):
        self.check_gate(True, VALIDATION_PROFILE="static", APM_RESULT="skipped")

    def test_full_validation_requires_successful_darwin_job(self):
        for result in ("success", "failure", "cancelled", "skipped"):
            with self.subTest(result=result):
                self.check_gate(result == "success", VALIDATION_PROFILE="darwin",
                                APM_RESULT="skipped", DARWIN_RESULT=result)

    def test_failed_change_detection_cannot_pass(self):
        for result in ("failure", "cancelled", "skipped"):
            self.check_gate(False, CHANGES_RESULT=result)

    def test_missing_or_unknown_classification_cannot_pass(self):
        self.check_gate(False, VALIDATION_PROFILE="")
        self.check_gate(False, VALIDATION_PROFILE="unexpected")

    def test_model_validation_is_required_only_when_routed(self):
        for required, result, expected in (
            ("true", "success", True),
            ("true", "failure", False),
            ("true", "skipped", False),
            ("true", "cancelled", False),
            ("false", "skipped", True),
            ("", "skipped", False),
        ):
            with self.subTest(required=required, result=result):
                self.check_gate(expected, MODEL_SUPPORT_REQUIRED=required, MODEL_SUPPORT_RESULT=result)

    def check_gate(self, expected, **overrides):
        environment = dict(os.environ, CHANGES_RESULT="success", VALIDATION_PROFILE="apm",
                           APM_RESULT="success", DARWIN_RESULT="skipped",
                           MODEL_SUPPORT_REQUIRED="false", MODEL_SUPPORT_RESULT="skipped")
        environment.update(overrides)
        result = subprocess.run(["bash", str(GATE)], env=environment, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, expected, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
