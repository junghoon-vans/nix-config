import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml


def _identity(dependency):
    return (
        dependency["repo_url"],
        dependency.get("virtual_path"),
        dependency.get("alias"),
        dependency.get("local_path"),
    )


def _dependencies(lock):
    dependencies = {_identity(dependency): dependency for dependency in lock["dependencies"]}
    if len(dependencies) != len(lock["dependencies"]):
        raise ValueError("APM lock contains duplicate dependency identities")
    return dependencies


def _assert_same_dependencies(before, after):
    previous = _dependencies(before)
    current = _dependencies(after)
    if previous.keys() != current.keys():
        raise ValueError("APM lock resolution changed dependency identities")
    for identity, dependency in previous.items():
        if (dependency.get("resolved_commit"), dependency.get("resolved_ref")) != (
            current[identity].get("resolved_commit"), current[identity].get("resolved_ref")
        ):
            raise ValueError(f"APM lock resolution changed dependency commit or ref for {identity[0]}")


def _assert_preserved_content(before, after):
    if before.get("local_deployed_file_hashes", {}) != after.get("local_deployed_file_hashes", {}):
        raise ValueError("APM lock regeneration changed authored content")
    previous = _dependencies(before)
    current = _dependencies(after)
    for identity, dependency in previous.items():
        candidate = current.get(identity)
        if candidate and (
            candidate.get("resolved_commit") == dependency.get("resolved_commit")
            and "exec_status" in dependency
            and (candidate.get("exec_status"), candidate.get("exec_allowed_types"))
            != (dependency.get("exec_status"), dependency.get("exec_allowed_types"))
        ):
            raise ValueError(f"APM lock regeneration changed executable approval for {identity[0]}")


def _assert_apm_version(apm, expected_version, *, cwd, env):
    if expected_version is None:
        return
    result = subprocess.run(
        [apm, "--version"], cwd=cwd, env=env, check=True,
        capture_output=True, text=True,
    )
    match = re.fullmatch(
        r"Agent Package Manager \(APM\) CLI version (\S+)(?: \([^)]+\))?",
        result.stdout.strip(),
    )
    if match is None or match[1] != expected_version:
        raise ValueError(
            f"APM executable reports {result.stdout.strip()!r}, expected {expected_version}"
        )


def regenerate_lock(
    root: Path,
    apm: str,
    *,
    update_dependencies: bool = True,
    expected_apm_version: str | None = None,
) -> None:
    """Regenerate the lock in the same user scope as production deployment."""
    root = Path(root)
    original = yaml.safe_load((root / "apm.lock.yaml").read_text())
    with tempfile.TemporaryDirectory(prefix=".apm-update-", dir=root) as directory:
        home = Path(directory)
        staging = home / ".apm"
        staging.mkdir(parents=True)
        for name in ("apm.yml", "apm.lock.yaml"):
            shutil.copy2(root / name, staging / name)
        shutil.copytree(root / "skills", staging / "skills")
        environment = dict(os.environ, HOME=str(home), APM_HOME=str(staging))
        # apm_version records the last lock producer, not necessarily this CLI:
        # upstream preserves it when resolution/deployment is a semantic no-op.
        _assert_apm_version(apm, expected_apm_version, cwd=staging, env=environment)
        lock_command = [apm, "lock"]
        if update_dependencies:
            lock_command.append("--update")
        subprocess.run(lock_command, cwd=staging, env=environment, check=True)
        resolved = yaml.safe_load((staging / "apm.lock.yaml").read_text())
        if not update_dependencies:
            _assert_same_dependencies(original, resolved)

        # Project scope can omit files that are approved for user scope.
        install_command = [
            apm, "install", "--no-frozen", "--global",
            "--target", "agent-skills", "--only", "apm", "--trust-bin",
        ]
        # Only this isolated pass may write the candidate lock. The workflow
        # separately replays the result with --frozen before publication.
        subprocess.run(install_command, cwd=staging, env=environment, check=True)
        generated = (staging / "apm.lock.yaml").read_bytes()
        materialized = yaml.safe_load(generated)
        _assert_same_dependencies(resolved, materialized)
        _assert_preserved_content(original, materialized)
        (root / "apm.lock.yaml").write_bytes(generated)
