#!/usr/bin/env python3
"""Report local agent worktrees, or interactively clean one verified target."""

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from typing import NamedTuple
from urllib.parse import quote


AGE = timedelta(days=14)
ARTIFACTS = ("node_modules", "build", ".gradle")
GITHUB_ORIGIN = re.compile(r"(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?")


class Unverified(Exception):
    """A probe could not establish that a worktree is safe to consider."""


def command(*args, cwd=None, allowed=(0,), timeout=15):
    try:
        result = subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, errors="surrogateescape", timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unverified(f"{args[0]} unavailable or timed out") from error
    if result.returncode not in allowed:
        raise Unverified(f"{args[0]} {args[1]} failed ({result.returncode})")
    return result


def payload(*args, kind=list):
    try:
        result = json.loads(command(*args).stdout)
    except ValueError as error:
        raise Unverified(f"{args[0]} returned invalid JSON") from error
    if not isinstance(result, kind) or (kind is list and any(not isinstance(row, dict) for row in result)):
        raise Unverified(f"{args[0]} returned unexpected data")
    return result


def collect(probe, *args):
    try:
        return probe(*args), None
    except Unverified as error:
        return None, str(error)


def timestamp(value):
    if isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if result.tzinfo is not None:
                return result
        except ValueError:
            pass
    return None


def directories(root):
    if not root.is_dir() or root.is_symlink():
        return []
    return sorted(path for path in root.iterdir() if path.is_dir() and not path.is_symlink())


def paseos(root):
    return [path for project in directories(root) for path in directories(project) if (path / ".git").exists()]


def related(row, path, ids):
    cwd = row.get("cwd")
    return row.get("workspaceId") in ids or (
        isinstance(cwd, str) and Path(cwd).is_relative_to(path)
    )


def paseo_snapshot():
    workspaces = payload("paseo", "workspace", "ls", "--background", "--json")
    agents = payload("paseo", "ls", "--global", "--all", "--json")
    terminals = payload("paseo", "terminal", "ls", "--all", "--json")
    for rows in (workspaces, agents, terminals):
        if any(not isinstance(row.get("cwd"), str) or "workspaceId" not in row for row in rows):
            raise Unverified("Paseo ownership metadata unavailable")
    return workspaces, agents, terminals


def paseo_owner(path, workspaces):
    matches = [row for row in workspaces if Path(row["cwd"]) == path]
    if len(matches) == 1 and matches[0].get("isolation") == "worktree":
        owner = matches[0]["workspaceId"]
        if isinstance(owner, str) and owner and not owner.startswith("-"):
            return owner
    return None


def paseo_activity(path, snapshot):
    workspaces, agents, terminals = snapshot
    owner = paseo_owner(path, workspaces)
    ids = {owner} if owner else set()
    attached = [row for row in agents if related(row, path, ids)]
    times = [timestamp(row.get("updatedAt")) for row in attached]
    last = max((time for time in times if time), default=None)
    if not ids:
        return last, "Paseo ownership not confirmed"
    if any(related(row, path, ids) for row in terminals):
        return last, "Paseo terminal still open"
    if any(row.get("archivedAt") is None or row.get("backgroundWork") or row.get("waitingOn") for row in attached):
        return last, "Paseo agent session not archived or still has work"
    if not times or None in times:
        return None, "Paseo activity unknown"
    return last, None


def omp_managed():
    rows = payload("omp", "worktree", "list", "--json")
    # OMP's clear preview flags broken Git registrations, not inactive registered checkouts.
    return {
        Path(row["path"]) for row in rows
        if row.get("kind") == "pr-checkout" and isinstance(row.get("path"), str)
        and not row.get("orphanReason")
    }


def omp_activity(index, home, paths):
    # OMP's transcript index: use file metadata only, never read message bodies.
    sessions = defaultdict(list)
    if not paths:
        return sessions
    marks = ",".join("?" for _ in paths)
    indexed = defaultdict(set)
    try:
        with closing(sqlite3.connect(f"{index.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
            for cwd, session_id, file in db.execute(
                f"SELECT cwd, session_id, path FROM files WHERE cwd IN ({marks})", tuple(map(str, paths))
            ):
                session_file = Path(file)
                indexed[Path(cwd)].add(session_file)
                try:
                    modified = datetime.fromtimestamp(session_file.stat().st_mtime, timezone.utc)
                except OSError:
                    modified = None
                sessions[Path(cwd)].append((session_id, modified))
    except sqlite3.Error as error:
        raise Unverified("OMP session index unavailable or unsupported") from error
    for path in paths:
        # Detect newer/unindexed sessions in the default home-relative bucket without opening them.
        bucket = "-" + re.sub(r"[/\\:]", "-", str(path.relative_to(home)))
        directory = index.parent / "sessions" / bucket
        if any(file not in indexed[path] for pattern in ("*.jsonl", "*.jsonl.gz") for file in directory.glob(pattern)):
            sessions[path].append((None, None))
    return sessions


def omp_lease_reason(rows):
    ids = sorted({sid for sid, _ in rows if sid})
    if not ids:
        return None
    leases = payload("omp", "session", "lease", "--json", "--", *ids, kind=dict)
    if not all(isinstance(leases.get(key), list) for key in ("held", "unknown")):
        return "OMP lease status unknown"
    if leases["held"] or leases["unknown"]:
        return "OMP session in use or lease unknown"
    return None


def omp_session_activity(path, sessions, managed, now):
    rows = sessions[path]
    if not rows or any(modified is None for _, modified in rows):
        return None, "OMP activity unknown"
    last = max(modified for _, modified in rows)
    if path not in managed:
        return last, "OMP did not verify a healthy linked Git worktree"
    if now - last < AGE:
        return last, None
    return last, omp_lease_reason(rows)


def git(path, *args, allowed=(0,)):
    return command("git", "--no-optional-locks", *args, cwd=path, allowed=allowed)


def status(path):
    files = git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching").stdout.split("\0")
    if any(row and not row.startswith("!! ") for row in files):
        return "tracked changes or untracked files", []
    ignored = {row[3:].rstrip("/") for row in files if row.startswith("!! ")}
    artifacts = [name for name in ARTIFACTS if name in ignored and (path / name).is_dir() and not (path / name).is_symlink()]
    return ("ignored files require review" if ignored else None), artifacts


def registered(path):
    if not (path / ".git").is_file() or (path / ".git").is_symlink():
        return False
    raw = git(path, "worktree", "list", "--porcelain", "-z").stdout
    for entry in raw.split("\0\0"):
        fields = entry.split("\0")
        if fields[0] == f"worktree {path}":
            return not any(field.split(" ", 1)[0] in ("locked", "prunable") for field in fields[1:])
    return False


def delivery(path, default_branches):
    branch = git(path, "symbolic-ref", "--quiet", "--short", "HEAD", allowed=(0, 1)).stdout.strip()
    if not branch:
        return "detached HEAD (PR ownership unknown)"
    origin = git(path, "remote", "get-url", "origin").stdout.strip()
    match = GITHUB_ORIGIN.fullmatch(origin)
    if not match:
        return "GitHub origin unavailable"
    repo = match[1]
    refs = payload("gh", "pr", "list", "--repo", repo, "--head", branch, "--state", "all", "--limit", "100",
                   "--json", "state,headRefOid,baseRefName,mergedAt")
    if any(pr.get("state") == "OPEN" for pr in refs):
        return "open pull request"
    if len(refs) == 100 or any(pr.get("state") not in ("CLOSED", "MERGED") for pr in refs):
        return "pull request history not verified"
    if repo not in default_branches:
        metadata = payload("gh", "repo", "view", repo, "--json", "defaultBranchRef", kind=dict)
        ref = metadata.get("defaultBranchRef")
        default_branches[repo] = ref.get("name") if isinstance(ref, dict) else None
    base = default_branches[repo]
    if not base or branch == base:
        return "default branch not verified or checked out"
    head = git(path, "rev-parse", "HEAD").stdout.strip()
    if any(pr.get("mergedAt") and pr.get("headRefOid") == head and pr.get("baseRefName") == base for pr in refs):
        return None  # Also covers squash merges with the exact worktree HEAD.
    current = payload("gh", "api", f"repos/{repo}/git/ref/heads/{quote(base)}", kind=dict)
    ref = current.get("object")
    upstream = ref.get("sha") if isinstance(ref, dict) else None
    if not isinstance(upstream, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", upstream):
        return "live default-branch commit not verified"
    result = git(path, "merge-base", "--is-ancestor", head, upstream, allowed=(0, 1, 128))
    return {0: None, 1: "HEAD not merged to default branch", 128: "live default-branch commit not available locally"}[result.returncode]


class Decision(NamedTuple):
    verdict: str
    detail: str
    artifacts: tuple[str, ...] = ()


def assess(path, activity, now, default_branches):
    last, reason = activity
    if reason:
        return Decision("HOLD", reason)
    if last is None or now - last < AGE:
        return Decision("HOLD", "last use unknown or less than 14 days ago")
    if not registered(path):
        return Decision("HOLD", "linked worktree not verified or locked")
    reason, artifacts = status(path)
    if reason:
        if artifacts:
            sizes = ", ".join(f"{name} ({disk_size(path / name)})" for name in artifacts)
            return Decision("ARTIFACT REVIEW", f"{reason}; inspect {sizes}", tuple(artifacts))
        return Decision("HOLD", reason)
    reason = delivery(path, default_branches)
    return Decision("HOLD", reason) if reason else Decision("WORKTREE REVIEW", "inactive and clean; delivery verified")


def disk_size(path):
    try:
        kib = int(command("du", "-sk", str(path)).stdout.split("\t", 1)[0])
        return f"{kib / 1024:.1f} MiB"
    except (Unverified, ValueError):
        return "size unknown"


class Review(NamedTuple):
    decision: Decision
    last_used: datetime | None
    owner: str | None


def reviews(home, groups, now):
    snapshot, paseo_error = collect(paseo_snapshot) if groups["Paseo"] else (None, None)
    managed, managed_error = collect(omp_managed) if groups["OMP"] else (None, None)
    sessions, index_error = collect(omp_activity, home / ".omp/agent/transcripts.db", home, [
        *groups["OMP"], *groups["Paseo"]
    ])
    bases = {}
    for tool, paths in groups.items():
        for path in paths:
            last = owner = None
            try:
                if tool == "Paseo":
                    if paseo_error:
                        raise Unverified(paseo_error)
                    owner = paseo_owner(path, snapshot[0])
                    last, reason = paseo_activity(path, snapshot)
                    if index_error:
                        reason = reason or index_error
                    else:
                        rows = sessions[path]
                        linked = [modified for _, modified in rows if modified]
                        last = max([*linked, *([last] if last else [])], default=None)
                        if not reason and any(at is None for _, at in rows):
                            reason = "linked OMP activity unknown"
                        if not reason and last and now - last >= AGE:
                            reason = omp_lease_reason(rows)
                else:
                    if managed_error or index_error:
                        raise Unverified(managed_error or index_error)
                    last, reason = omp_session_activity(path, sessions, managed, now)
                decision = assess(path, (last, reason), now, bases)
            except (Unverified, OSError) as error:
                decision = Decision("HOLD", str(error))
            yield tool, path, Review(decision, last, owner)


def print_review(home, path, review):
    last_used = review.last_used.isoformat(timespec="seconds") if review.last_used else "unknown"
    decision = review.decision
    print(f"  {decision.verdict} | {disk_size(path)} | last used {last_used} | {str(path.relative_to(home))!r} | {decision.detail}")


def report(home):
    now = datetime.now(timezone.utc)
    groups = {"Paseo": paseos(home / ".paseo/worktrees"), "OMP": directories(home / ".omp/wt")}
    print(f"{now.isoformat(timespec='seconds')} | Worktree review (read only, minimum idle age: {AGE.days} days)")
    for tool, paths in groups.items():
        print(f"{tool}: {len(paths)} directories")
    for tool, path, review in reviews(home, groups, now):
        print_review(home, path, review)
    print()


def select_worktree(home, value):
    path = home / Path(value).expanduser()
    for tool, root, depth in (("Paseo", home / ".paseo/worktrees", 2), ("OMP", home / ".omp/wt", 1)):
        if path.is_relative_to(root) and len(path.relative_to(root).parts) == depth:
            if path.is_dir() and path.resolve(strict=True) == path:
                if not Path.cwd().resolve().is_relative_to(path):
                    return tool, path
                raise Unverified("leave the selected worktree before cleaning it")
    raise Unverified("select a real worktree directory under ~/.paseo/worktrees or ~/.omp/wt")


def identity(path):
    stat = path.lstat()
    return stat.st_dev, stat.st_ino


def inspect_artifact(target):
    if target.is_symlink() or not target.is_dir() or os.path.ismount(target):
        raise Unverified("artifact is not an ordinary directory")
    device, _ = identity(target)

    def fail(error):
        raise error

    for parent, dirs, files in os.walk(target, followlinks=False, onerror=fail):
        if any(name == ".git" or name == ".env" or name.startswith(".env.") for name in (*dirs, *files)):
            raise Unverified("artifact contains Git metadata or an environment file")
        for name in dirs:
            child = Path(parent) / name
            if not child.is_symlink() and (identity(child)[0] != device or os.path.ismount(child)):
                raise Unverified("artifact contains a mounted directory")


def apply_cleanup(tool, path, target, owner):
    if target != path:
        if not shutil.rmtree.avoids_symlink_attacks:
            raise Unverified("platform cannot safely remove an artifact directory")
        shutil.rmtree(target)
    elif tool == "Paseo":
        if owner is None:
            raise Unverified("Paseo workspace ownership is unconfirmed")
        command("paseo", "workspace", "archive", owner, timeout=150)
    else:
        git(path, "worktree", "remove", "--", str(path))
    if os.path.lexists(target):
        raise Unverified("cleanup did not remove the selected path; inspect it before retrying")


def clean(home, selected):
    if not sys.stdin.isatty():
        raise Unverified("cleanup requires an interactive terminal")
    tool, path = select_worktree(home, selected or input("Worktree path from make worktree-report: ").strip())
    groups = {"Paseo": [], "OMP": []}
    groups[tool] = [path]

    def refresh():
        return next(reviews(home, groups, datetime.now(timezone.utc)))[2]

    initial = refresh()
    print_review(home, path, initial)
    decision = initial.decision
    if decision.verdict == "HOLD":
        raise Unverified("no verified cleanup action for this worktree")
    if decision.artifacts:
        artifact = input(f"Artifact to remove ({', '.join(decision.artifacts)}; blank cancels): ").strip()
        if not artifact:
            return
        if artifact not in decision.artifacts:
            raise Unverified("select exactly one listed artifact")
        target = path / artifact
        action = "Permanently remove this generated directory"
    else:
        target = path
        action = "Archive the workspace and remove its checkout" if tool == "Paseo" else "Remove the linked Git worktree"
    before = identity(path), identity(target), git(path, "rev-parse", "HEAD").stdout
    print(f"{action}: {str(target)!r} ({disk_size(target)}).")
    if target == path and tool == "Paseo":
        print("Paseo may run the workspace's configured teardown.")
    if input("Type yes to confirm: ") != "yes":
        print("Canceled; no changes made.")
        return

    current = refresh()
    latest = current.decision
    still_eligible = target.name in latest.artifacts if target != path else latest.verdict == "WORKTREE REVIEW"
    if not still_eligible or current.owner != initial.owner or current.last_used != initial.last_used:
        raise Unverified(f"cleanup canceled: worktree state changed ({latest.detail})")
    if target != path:
        inspect_artifact(target)
    if select_worktree(home, str(path)) != (tool, path) or before != (
        identity(path), identity(target), git(path, "rev-parse", "HEAD").stdout
    ):
        raise Unverified("cleanup canceled: selected path or checkout changed")
    apply_cleanup(tool, path, target, current.owner)
    print(f"Removed {str(target)!r}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clean", nargs="?", const="", metavar="WORKTREE", help="verify and confirm one cleanup")
    args = parser.parse_args()
    home = Path.home().resolve()
    try:
        if args.clean is None:
            report(home)
        else:
            clean(home, args.clean)
    except (Unverified, OSError, EOFError, KeyboardInterrupt) as error:
        print(f"Worktree report: {error or 'canceled'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
