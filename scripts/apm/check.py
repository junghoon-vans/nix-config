#!/usr/bin/env python3

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import yaml


def snapshot(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def check_deployment(repository, destination):
    lock = yaml.safe_load((repository / "apm.lock.yaml").read_text())
    expected = dict(lock["local_deployed_file_hashes"])
    for dependency in lock["dependencies"]:
        expected.update(dependency.get("deployed_file_hashes", {}))

    actual = {
        f".agents/skills/{path.as_posix()}": "sha256:" + hashlib.sha256(content).hexdigest()
        for path, content in snapshot(destination).items()
    }
    assert actual.keys() == expected.keys(), (
        f"Missing locked files: {expected.keys() - actual.keys()}; "
        f"unexpected files: {actual.keys() - expected.keys()}"
    )
    for path, digest in expected.items():
        assert actual[path] == digest, f"Unexpected deployed content: {path}"


def check_rejected_inputs(repository, home, command, environment):
    fixture = home / "invalid-inputs"
    fixture.mkdir()
    shutil.copytree(repository / "skills", fixture / "skills")
    manifest = (repository / "apm.yml").read_bytes()
    locked = (repository / "apm.lock.yaml").read_bytes()
    authored = fixture / "skills/jira-cloud-formatting/SKILL.md"
    original = authored.read_bytes()
    paths = [home / ".apm", home / ".agents", home / ".local/share/nix-config/omp-skills"]
    before = [snapshot(path) for path in paths]
    for failure in ("missing lock", "manifest drift", "local content drift"):
        (fixture / "apm.yml").write_bytes(manifest)
        (fixture / "apm.lock.yaml").write_bytes(locked)
        authored.write_bytes(original)
        if failure == "missing lock":
            (fixture / "apm.lock.yaml").unlink()
        elif failure == "manifest drift":
            data = yaml.safe_load(manifest)
            data["dependencies"]["apm"].append({"path": "./skills/not-locked"})
            (fixture / "apm.yml").write_text(yaml.safe_dump(data))
        else:
            authored.write_bytes(original + b"\nUnreviewed skill change.\n")
        result = subprocess.run(
            [*command[:2], str(fixture), command[3]], env=environment, capture_output=True, text=True
        )
        assert result.returncode != 0, f"Accepted {failure}"
        assert [snapshot(path) for path in paths] == before, f"Published changes after {failure}"


def write_skill(skills, name, description):
    directory = skills / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n{description}\n")


def check_omp(home, omp, environment):
    project = home / "project"
    project.mkdir()
    write_skill(project / ".agents/skills", "project-only-fixture", "Project fallback fixture")
    result = subprocess.run(
        [omp, "render-system", "--no-project", "--no-rules", "--print"],
        cwd=project, env=environment, check=True, capture_output=True, text=True,
    )
    prompt = result.stdout
    assert re.search(r"^- jira-cloud-formatting: (?!Foreign duplicate fixture).+", prompt, re.MULTILINE), (
        "The locked nix-config skill did not win the unqualified name"
    )
    assert re.search(r"^- \S+/jira-cloud-formatting: Foreign duplicate fixture$", prompt, re.MULTILINE), (
        "The different same-named skill is not available under a namespace"
    )
    assert "- global-only-fixture: Global fallback fixture" in prompt, "Lost other global skills"
    assert "- project-only-fixture: Project fallback fixture" in prompt, "Lost project skills"


def main():
    repository, home = map(Path, sys.argv[1:3])
    apm, omp = sys.argv[3:]
    environment = dict(os.environ, HOME=str(home), APM_HOME=str(home / ".apm"))
    for key in ("PI_CONFIG_FILES", "PI_CODING_AGENT_DIR", "PI_CONFIG_DIR"):
        environment.pop(key, None)
    command = ["bash", str(repository / "scripts/apm/setup-apm.sh"), str(repository), apm]
    destination = home / ".local/share/nix-config/omp-skills"
    global_apm, global_skills = home / ".apm", home / ".agents/skills"
    global_apm.mkdir()
    (global_apm / "apm.yml").write_text("name: other-global-project\n")
    (global_apm / "apm.lock.yaml").write_text("lockfile_version: '1'\ndependencies: []\n")
    write_skill(global_skills, "jira-cloud-formatting", "Foreign duplicate fixture")
    write_skill(global_skills, "global-only-fixture", "Global fallback fixture")
    before = snapshot(global_apm), snapshot(global_skills)

    subprocess.run(command, env=environment, check=True)
    check_deployment(repository, destination)
    check_omp(home, omp, environment)
    write_skill(destination, "retired-fixture", "Old managed skill")
    subprocess.run(command, env=environment, check=True)
    check_deployment(repository, destination)
    assert (snapshot(global_apm), snapshot(global_skills)) == before, "Changed the shared global install"
    check_rejected_inputs(repository, home, command, environment)
    print("Locked OMP skills verified: preferred name, namespaced duplicate, global and project fallbacks, "
          "managed refresh, and unchanged global inputs and skills.")


if __name__ == "__main__":
    main()
