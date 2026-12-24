#!/usr/bin/env python3
"""Guard APM's local receipt binding and refresh a remounted macOS device number."""

import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import uuid


def receipt_path(home):
    key = hashlib.sha256(f"{home}|user".encode()).hexdigest()
    return home / f".apm/deployment-receipts/{key}.json"


def skill_claims(data):
    return {
        (row["value"], row["active_owner"])
        for row in data["records"]
        if row["kind"] == "project-relative" and row["value"].startswith(".agents/skills/")
    }


def refresh_device(home, check_only=False, staged_home=None):
    home = home.resolve()
    identity = home / ".apm-local/installation"
    receipt = receipt_path(home)

    def refuse():
        raise SystemExit(
            f"APM: invalid receipt binding at {receipt}; preserve local skills and "
            "installation evidence and inspect them before retrying."
        )

    # Do not follow linked or non-regular evidence, including parent directories.
    for path in (identity, receipt):
        for member in (path, *path.parents):
            if member == home:
                break
            if member.is_symlink():
                refuse()
        if os.path.lexists(path) and not path.is_file():
            refuse()
    if not receipt.exists():
        return
    if not identity.is_file():
        refuse()
    try:
        installation = identity.read_text(encoding="ascii").strip()
        if uuid.UUID(hex=installation).hex != installation:
            refuse()
        data = json.loads(receipt.read_text(encoding="utf-8"))
        current = home.stat()
        recorded = data.get("root_identity")
        if (
            type(data.get("version")) is not int
            or data["version"] != 1
            or data.get("root") != home.as_posix()
            or data.get("scope") != "user"
            or data.get("installation") != installation
            or not isinstance(recorded, list)
            or len(recorded) != 2
            or any(type(value) is not int for value in recorded)
            or recorded[1] != current.st_ino
            or (
                "root_birth_time" in data
                and (
                    type(data["root_birth_time"]) not in (int, float)
                    or data["root_birth_time"] != getattr(current, "st_birthtime", None)
                )
            )
        ):
            refuse()
    except (OSError, ValueError, UnicodeError, AttributeError):
        refuse()
    if staged_home is not None:
        try:
            staged = json.loads(receipt_path(staged_home.resolve()).read_text(encoding="utf-8"))
            if not skill_claims(data) <= skill_claims(staged):
                raise SystemExit(3)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            refuse()
    if check_only or sys.platform != "darwin" or recorded[0] == current.st_dev:
        return

    # Darwin st_dev identifies the current mount, not a persistent volume.
    # Keep the installation UUID, inode, hashes, owners and destinations intact.
    data["root_identity"] = [current.st_dev, current.st_ino]
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=receipt.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), stat.S_IMODE(receipt.stat().st_mode))
            json.dump(data, stream, sort_keys=True, indent=2)
            stream.write("\n")
        os.replace(temporary, receipt)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print("APM: refreshed macOS receipt device number; installation and ownership preserved.")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args not in ([], ["--check"]) and not (len(args) == 2 and args[0] == "--check"):
        raise SystemExit("usage: refresh-receipt-device.py [--check [STAGED_HOME]]")
    refresh_device(Path.home(), check_only=bool(args), staged_home=Path(args[1]) if len(args) == 2 else None)
