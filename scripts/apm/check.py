#!/usr/bin/env python3

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml


def load_lock(path):
    return yaml.safe_load(path.read_text())


def apm_version(apm):
    result = subprocess.run([apm, "--version"], check=True, capture_output=True, text=True)
    output = result.stdout + result.stderr
    match = re.search(r"\bversion\s+(\d+)\.(\d+)\.(\d+)\b", output)
    assert match, f"Could not parse APM version from {output!r}"
    return tuple(map(int, match.groups()))


def check_deployment(repository, home, overrides=None):
    source = load_lock(repository / "apm.lock.yaml")
    overrides = overrides or {}
    # Verify the complete committed skill payload, not just CLI exit status.
    for dependency in source["dependencies"]:
        for relative, expected in dependency.get("deployed_file_hashes", {}).items():
            expected = overrides.get(relative, expected)
            path = home / relative
            assert path.is_file(), f"Missing deployed file: {relative}"
            actual = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
            assert actual == expected, f"Unexpected deployed content: {relative}"
    assert (home / ".apm/apm.lock.yaml").read_bytes() == (
        repository / "apm.lock.yaml"
    ).read_bytes(), "Install did not preserve the committed lock byte-for-byte"
    receipts = [
        json.loads(path.read_text())
        for path in (home / ".apm/deployment-receipts").glob("*.json")
    ]
    owners = {
        record["value"]: record["active_owner"]
        for receipt in receipts
        if receipt["scope"] == "user"
        for record in receipt["records"]
        if record["target"] == "agent-skills"
    }
    assert owners, "Global installation did not record user-scope ownership"
    check_authored_skills(repository, home, source, owners)


def check_authored_skills(repository, home, lock, owners):
    expected_files = set()
    hashes = lock["local_deployed_file_hashes"]
    for directory in (repository / "skills").iterdir():
        if not (directory / "SKILL.md").is_file():
            continue
        for path in directory.rglob("*"):
            if path.is_file():
                relative = (
                    Path(".agents/skills") / directory.name / path.relative_to(directory)
                ).as_posix()
                expected_files.add(relative)
                deployed = home / relative
                assert deployed.is_file(), f"Missing authored skill asset: {relative}"
                content = deployed.read_bytes()
                assert content == path.read_bytes(), f"Authored skill changed: {relative}"
                actual = "sha256:" + hashlib.sha256(content).hexdigest()
                assert hashes.get(relative) == actual, f"Missing or incorrect locked hash: {relative}"
                assert owners.get(relative) == ".", f"Wrong APM root package owner: {relative}"
    assert hashes.keys() == expected_files, "Root package lock and authored skill files differ"


def simulate_remount(home):
    receipt = next((home / ".apm/deployment-receipts").glob("*.json"))
    data = json.loads(receipt.read_text())
    data["root_identity"][0] += 2
    receipt.write_text(json.dumps(data))
    return receipt


def deployment_snapshot(home):
    paths = [
        home / ".agents",
        home / ".apm/deployment-receipts",
        home / ".apm/skills",
        home / ".apm-local",
    ]
    result = {
        str(path.relative_to(home)): path.read_bytes()
        for root in paths
        for path in root.rglob("*")
        if path.is_file()
    }
    for name in ("apm.yml", "apm.lock.yaml"):
        result[name] = (home / ".apm" / name).read_bytes()
    return result


def check_shared_global_scope(home, command, environment):
    for name, content in (
        ("apm.lock.yaml", b"lockfile_version: '1'\ndependencies: []\n"),
        ("apm.yml", b"name: another-global-project\n"),
    ):
        path = home / ".apm" / name
        original = path.read_bytes()
        path.write_bytes(content)
        before = deployment_snapshot(home)
        result = subprocess.run(command, env=environment, check=True, capture_output=True, text=True)
        assert f"existing {name} differs" in result.stdout, result.stdout
        assert deployment_snapshot(home) == before, "Overwrote foreign global inputs or skills"
        path.write_bytes(original)

    # Reproduce an older setup copying this repo's inputs into a mixed deployment.
    receipt = next((home / ".apm/deployment-receipts").glob("*.json"))
    original = receipt.read_bytes()
    data = json.loads(original)
    relative = ".agents/skills/foreign-owner/SKILL.md"
    skill = home / relative
    skill.parent.mkdir()
    skill.write_text("Skill from a separate global package.\n")
    data["records"].append({
        "kind": "project-relative",
        "value": relative,
        "target": "codex",
        "active_owner": "another/package",
    })
    receipt.write_text(json.dumps(data))
    before = deployment_snapshot(home)
    result = subprocess.run(command, env=environment, check=True, capture_output=True, text=True)
    assert "receipts include skills outside this lock" in result.stdout, result.stdout
    assert deployment_snapshot(home) == before, "Changed a mixed deployment"
    receipt.write_bytes(original)
    skill.unlink()
    skill.parent.rmdir()


def check_rejected_inputs(repository, home, apm, environment):
    fixture = home / "invalid-inputs"
    fixture.mkdir()
    shutil.copytree(repository / "skills", fixture / "skills")
    manifest = (repository / "apm.yml").read_bytes()
    locked = (repository / "apm.lock.yaml").read_bytes()
    (fixture / "apm.yml").write_bytes(manifest)
    (fixture / "apm.lock.yaml").write_bytes(locked)
    local = fixture / "skills/jira-cloud-formatting/SKILL.md"
    original = local.read_bytes()

    baseline = deployment_snapshot(home)
    for failure in ("missing lock", "manifest drift", "local content drift"):
        (fixture / "apm.yml").write_bytes(manifest)
        (fixture / "apm.lock.yaml").write_bytes(locked)
        local.write_bytes(original)
        if failure == "missing lock":
            (fixture / "apm.lock.yaml").unlink()
        elif failure == "manifest drift":
            data = yaml.safe_load(manifest)
            data["dependencies"]["apm"].append({"path": "./skills/not-locked"})
            (fixture / "apm.yml").write_text(yaml.safe_dump(data))
        else:
            local.write_bytes(original + b"\nUnreviewed skill change.\n")
        result = subprocess.run(
            ["bash", str(repository / "scripts/apm/setup-apm.sh"), str(fixture), apm],
            env=environment, capture_output=True, text=True,
        )
        assert result.returncode != 0, f"Accepted {failure}"
        assert deployment_snapshot(home) == baseline, f"Changed deployment or inputs after {failure}"
    shutil.rmtree(fixture)


def check_project_scope(repository, home, apm, environment):
    project = home / "project"
    project.mkdir()
    shutil.copytree(repository / "skills", project / "skills")
    (project / "apm.yml").write_text(yaml.safe_dump({
        "name": "project-skills",
        "version": "1.0.0",
        "dependencies": {"apm": [{"path": "./skills/jira-cloud-formatting"}]},
    }))
    global_inputs = {
        name: (home / ".apm" / name).read_bytes()
        for name in ("apm.yml", "apm.lock.yaml")
    }
    command = [apm, "install", "--target", "agent-skills", "--only", "apm"]
    subprocess.run(command, cwd=project, env=environment, check=True)
    lock = (project / "apm.lock.yaml").read_bytes()
    subprocess.run(command + ["--frozen"], cwd=project, env=environment, check=True)
    assert (project / "apm.lock.yaml").read_bytes() == lock, "Project frozen install changed lock"
    assert (project / ".agents/skills/jira-cloud-formatting/SKILL.md").read_bytes() == (
        repository / "skills/jira-cloud-formatting/SKILL.md"
    ).read_bytes(), "Project did not materialize its authored skill"
    for name, content in global_inputs.items():
        assert (home / ".apm" / name).read_bytes() == content, "Project replaced global inputs"


def main():
    repository, home, apm = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    environment = dict(os.environ, HOME=str(home))
    command = ["bash", str(repository / "scripts/apm/setup-apm.sh"), str(repository), apm]
    frozen_checks_hashes = apm_version(apm) >= (0, 36, 0)
    # Fresh homes can be initialized from the validated repository inputs.
    subprocess.run(command, env=environment, check=True)
    check_deployment(repository, home)
    check_shared_global_scope(home, command, environment)
    simulate_remount(home)
    subprocess.run(command, env=environment, check=True)
    check_deployment(repository, home)
    skill = home / ".agents/skills/documentation/SKILL.md"
    relative = ".agents/skills/documentation/SKILL.md"
    original_skill = skill.read_bytes()
    edited = original_skill + b"\nLocal user note.\n"
    skill.write_bytes(edited)
    unrelated = home / ".agents/skills/local-only/SKILL.md"
    unrelated.parent.mkdir()
    unrelated.write_text("User-owned skill.\n")
    simulate_remount(home)
    lock_before_edit_check = (home / ".apm/apm.lock.yaml").read_bytes()
    result = subprocess.run(command, env=environment, capture_output=True, text=True)
    output = result.stdout + result.stderr
    if frozen_checks_hashes:
        assert result.returncode != 0, "APM 0.36+ accepted an edited file in a frozen install"
        assert "--frozen" in output and relative in output, (
            f"APM 0.36+ failed for a reason other than the edited locked file:\n{output}"
        )
        assert (home / ".apm/apm.lock.yaml").read_bytes() == lock_before_edit_check, (
            "Rejected frozen install changed the user lock"
        )
    else:
        assert result.returncode == 0, output
    assert skill.read_bytes() == edited, "Reinstall overwrote a user-edited skill"
    assert unrelated.read_text() == "User-owned skill.\n", "Reinstall removed a user-owned skill"
    check_deployment(
        repository, home, {relative: "sha256:" + hashlib.sha256(edited).hexdigest()}
    )
    if frozen_checks_hashes:
        # APM 0.36+ correctly refuses the edited file; restore the committed bytes
        # before proving a valid frozen install and testing receipt rejection.
        skill.write_bytes(original_skill)
        subprocess.run(command, env=environment, check=True)
        check_deployment(repository, home)
    # A device-only change is recoverable; a different installation or directory
    # must fail before changing any user deployment, even if upstream can rebind it.
    receipt = simulate_remount(home)
    valid = json.loads(receipt.read_text())
    current = home.stat()
    guard = [sys.executable, "-B", str(repository / "scripts/apm/refresh-receipt-device.py")]
    baseline = deployment_snapshot(home)
    subprocess.run(guard + ["--check"], env=environment, check=True)
    assert deployment_snapshot(home) == baseline, "Receipt preflight changed user state"
    cases = [
        ("installation", {"installation": "1" * 32 if valid["installation"] == "0" * 32 else "0" * 32}, True),
        ("root", {"root": f"{home}-other"}, False),
        ("scope", {"scope": "project"}, False),
        ("root inode after remount", {"root_identity": [valid["root_identity"][0], current.st_ino + 1]}, True),
        ("root inode", {"root_identity": [current.st_dev, current.st_ino + 1]}, False),
        ("malformed root identity", {"root_identity": [True, current.st_ino]}, False),
    ]
    if "root_birth_time" in valid:
        changed_birth = valid["root_birth_time"] + 1
        cases.extend([
            ("root birth time after remount", {"root_birth_time": changed_birth}, False),
            ("root birth time", {"root_birth_time": changed_birth,
                                 "root_identity": [current.st_dev, current.st_ino]}, False),
        ])
    for label, changes, end_to_end in cases:
        invalid = dict(valid)
        invalid.update(changes)
        receipt.write_text(json.dumps(invalid))
        before = deployment_snapshot(home)
        result = subprocess.run(
            command if end_to_end else guard + ["--check"],
            env=environment, capture_output=True, text=True,
        )
        assert result.returncode != 0, f"Accepted mismatched {label}"
        assert "invalid receipt binding" in result.stderr, f"Wrong rejection for {label}: {result.stderr}"
        assert deployment_snapshot(home) == before, f"Changed user state after mismatched {label}"
    receipt.write_text(json.dumps(valid))
    identity = home / ".apm-local/installation"
    for path in (identity, receipt):
        backup = path.with_name(path.name + ".check-backup")
        path.rename(backup)
        try:
            modes = ("missing", "symlink") if path == identity else ("symlink",)
            for mode in modes:
                if mode == "symlink":
                    path.symlink_to(backup.name)
                before = deployment_snapshot(home)
                result = subprocess.run(guard + ["--check"], env=environment, capture_output=True, text=True)
                assert result.returncode != 0, f"Accepted {mode} {path.name}"
                assert "invalid receipt binding" in result.stderr, result.stderr
                assert deployment_snapshot(home) == before, f"Changed user state with {mode} {path.name}"
                if mode == "symlink":
                    path.unlink()
        finally:
            if path.is_symlink():
                path.unlink()
            backup.rename(path)
    if sys.platform == "darwin":
        mode = receipt.stat().st_mode
        subprocess.run(guard, env=environment, check=True)
        expected = dict(valid, root_identity=[current.st_dev, current.st_ino])
        assert json.loads(receipt.read_text()) == expected, "Remount recovery changed receipt evidence"
        assert receipt.stat().st_mode == mode, "Remount recovery changed receipt permissions"
        receipt.write_text(json.dumps(valid))
    subprocess.run(command, env=environment, check=True)
    assert json.loads(receipt.read_text())["root_identity"] == [current.st_dev, current.st_ino], (
        "Valid remounted receipt was not rebound to the current device"
    )
    if frozen_checks_hashes:
        check_deployment(repository, home)
        edit_policy = "edited frozen hashes refused without writes"
    else:
        check_deployment(
            repository, home, {relative: "sha256:" + hashlib.sha256(edited).hexdigest()}
        )
        edit_policy = "edited skills preserved"
    check_rejected_inputs(repository, home, apm, environment)
    check_project_scope(repository, home, apm, environment)
    assert not (home / ".agents/skills/officecli").exists(), "Common setup deployed a host-only skill"
    print("Global frozen deployment verified: tracked lock, authored skill hashes and owners, "
          f"repeat install, remount recovery, {edit_policy}, invalid bindings and inputs refused, "
          "project scope isolated.")


if __name__ == "__main__":
    main()
