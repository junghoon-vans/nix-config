#!/usr/bin/env python3
"""Refuse a provider cutover before APM uninstall can partly remove edited skills."""

import hashlib
import json
from pathlib import Path
import sys


def verify(home, packages):
    key = hashlib.sha256(f"{home}|user".encode()).hexdigest()
    receipt = home / f".apm/deployment-receipts/{key}.json"
    for directory in (receipt, receipt.parent, receipt.parent.parent, home / ".agents", home / ".agents/skills"):
        if directory.is_symlink():
            raise ValueError(f"unexpected symlink: {directory.relative_to(home)}")
    records = json.loads(receipt.read_text())["records"]
    for package in packages:
        skill = Path(".agents/skills") / package.rsplit("/", 1)[1]
        directory = home / skill
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"missing or unsafe skill directory: {skill}")
        expected = {
            Path(row["value"]): row["content_hash"]
            for row in records
            if row["kind"] == "project-relative" and row["target"] == "agent-skills"
            and row["active_owner"] == package and row["content_hash"]
            and row["value"].startswith(f"{skill}/")
        }
        if skill / "SKILL.md" not in expected:
            raise ValueError(f"no local APM receipt for {skill / 'SKILL.md'}")
        for path in directory.rglob("*"):
            relative = path.relative_to(home)
            if path.is_symlink():
                raise ValueError(f"unexpected symlink: {relative}")
            if path.is_dir():
                continue
            if not path.is_file() or relative not in expected:
                raise ValueError(f"not owned by the retiring APM provider: {relative}")
            digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != expected.pop(relative):
                raise ValueError(f"locally edited file: {relative}")
        if expected:
            raise ValueError(f"missing managed file: {min(expected)}")


if __name__ == "__main__":
    try:
        verify(Path.home().resolve(), sys.argv[1:])
    except (KeyError, OSError, TypeError, ValueError) as error:
        sys.exit(f"APM provider migration refused: {error}")
