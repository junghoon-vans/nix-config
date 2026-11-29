import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

SPEC = importlib.util.spec_from_file_location(
    "update_tagged_skills", Path(__file__).with_name("update-tagged-skills.py")
)
updater = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(updater)


@unittest.skipUnless(os.environ.get("APM_TEST_APM"), "set APM_TEST_APM to the pinned APM executable")
class TaggedSkillsDeploymentTests(unittest.TestCase):
    def test_tag_update_refreshes_attestation_without_adopting_local_edits(self):
        apm = os.environ["APM_TEST_APM"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            authored = root / "skills/authored/SKILL.md"
            authored.parent.mkdir(parents=True)
            authored.write_text("---\nname: authored\ndescription: Local regression fixture.\n---\n")
            archify_commit = "58ab0b98d2d0def8e49dced705c7b566936723ec"
            manifest = {
                "name": "updater-regression", "version": "1.0.0",
                "executables": {"allow": {f"tt-a1i/archify/archify#{archify_commit}": {"bin": True}}},
                "dependencies": {"apm": [{
                    "git": "https://github.com/mattpocock/skills.git",
                    "path": "skills/engineering/diagnosing-bugs", "ref": "v1.3.1",
                }, {
                    "git": "https://github.com/tt-a1i/archify.git",
                    "path": "archify", "ref": archify_commit,
                }]},
            }
            (root / "apm.yml").write_text(yaml.safe_dump(manifest))
            home = root / "home"
            apm_home = home / ".apm"
            apm_home.mkdir(parents=True)
            shutil.copyfile(root / "apm.yml", apm_home / "apm.yml")
            shutil.copytree(root / "skills", apm_home / "skills")
            environment = dict(os.environ, HOME=str(home), APM_HOME=str(apm_home))
            install = [apm, "install", "--global", "--target", "agent-skills", "--only", "apm", "--trust-bin"]
            subprocess.run(
                install + ["--no-frozen"],
                cwd=root, env=environment, check=True, capture_output=True,
            )
            shutil.copyfile(apm_home / "apm.lock.yaml", root / "apm.lock.yaml")
            executable = ".agents/skills/archify/bin/archify.mjs"
            original_executable = (home / executable).read_bytes()
            relative = ".agents/skills/diagnosing-bugs/SKILL.md"
            authored_path = ".agents/skills/authored/SKILL.md"
            authored_hashes = yaml.safe_load((root / "apm.lock.yaml").read_bytes())["local_deployed_file_hashes"]
            self.assertIn(authored_path, authored_hashes)
            deployed = home / relative
            local_edit = deployed.read_bytes() + b"Local user note.\n"
            deployed.write_bytes(local_edit)
            manifest["dependencies"]["apm"][0]["ref"] = "v1.3.2"
            (root / "apm.yml").write_text(yaml.safe_dump(manifest))
            home_before = {
                str(path.relative_to(home)): path.read_bytes()
                for path in home.rglob("*") if path.is_file()
            }
            with patch.dict(os.environ, HOME=str(home), APM_HOME=str(apm_home)):
                updater.regenerate_lock(root, apm)
            lock = yaml.safe_load((root / "apm.lock.yaml").read_text())
            self.assertEqual(lock["local_deployed_file_hashes"], authored_hashes)
            # Published v1.3.2 payload, independently observed in the original CI replay.
            expected = "sha256:849198df88cdb65fd0d97236604c1fca7ff2f22d2f705f9724a800d0266b118d"
            diagnosing = next(row for row in lock["dependencies"] if row["name"] == "diagnosing-bugs")
            self.assertEqual(diagnosing["deployed_file_hashes"][relative], expected)
            rows = [row for row in lock["deployments"] if row["value"] == relative]
            self.assertEqual([row["content_hash"] for row in rows], [expected])
            self.assertEqual(deployed.read_bytes(), local_edit)
            self.assertEqual({
                str(path.relative_to(home)): path.read_bytes()
                for path in home.rglob("*") if path.is_file()
            }, home_before)

            replay = root / "replay"
            replay_apm = replay / ".apm"
            replay_apm.mkdir(parents=True)
            for name in ("apm.yml", "apm.lock.yaml"):
                shutil.copyfile(root / name, replay_apm / name)
            shutil.copytree(root / "skills", replay_apm / "skills")
            subprocess.run(
                install + ["--frozen"], cwd=root, check=True,
                env=dict(environment, HOME=str(replay), APM_HOME=str(replay_apm)),
            )
            self.assertEqual((replay / executable).read_bytes(), original_executable)
            self.assertEqual((replay / authored_path).read_bytes(), authored.read_bytes())
            self.assertEqual((replay_apm / "apm.lock.yaml").read_bytes(), (root / "apm.lock.yaml").read_bytes())


if __name__ == "__main__":
    unittest.main()
