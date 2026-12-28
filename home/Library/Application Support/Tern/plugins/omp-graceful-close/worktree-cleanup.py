import json
import os
from pathlib import Path
import subprocess
import sys

GIT = "/usr/bin/git"
WT = "/run/current-system/sw/bin/wt"
PARENT_PREFIX = b"worktrunk.state."
PARENT_SUFFIX = b".vars.overseer-parent"


def run(*argv):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, check=False)


def git(repo, *args):
    return run(GIT, "--git-dir", repo, *args)


def linked_worktrees(repo):
    result = git(repo, "worktree", "list", "--porcelain", "-z")
    if result.returncode:
        return {}
    trees = {}
    # The first record is the primary checkout, even in a bare repository.
    for record in result.stdout.split(b"\0\0")[1:]:
        fields = {key: value for key, _, value in (field.partition(b" ") for field in record.split(b"\0"))}
        ref = fields.get(b"branch", b"")
        if ref.startswith(b"refs/heads/") and b"worktree" in fields and not fields.keys() & {b"locked", b"prunable"}:
            trees[os.fsdecode(fields[b"worktree"])] = os.fsdecode(ref.removeprefix(b"refs/heads/"))
    return trees


def parent_links(repo):
    result = git(repo, "config", "--local", "--null", "--get-regexp", r"^worktrunk\.state\..+\.vars\.overseer-parent$")
    links = {}
    if not result.returncode:
        for record in result.stdout.rstrip(b"\0").split(b"\0"):
            key, _, parent = record.partition(b"\n")
            branch = os.fsdecode(key.removeprefix(PARENT_PREFIX).removesuffix(PARENT_SUFFIX))
            # More than one value is ambiguous, even if the values agree.
            links[branch] = None if branch in links else os.fsdecode(parent)
    return links


def checkout(cwd, *args):
    return run(GIT, "-C", cwd, *args)


def gitdir_identity(path):
    result = checkout(path, "rev-parse", "--absolute-git-dir")
    if result.returncode:
        return None
    directory = Path(os.fsdecode(result.stdout.removesuffix(b"\n")))
    try:
        info = directory.stat()
    except OSError:
        return None
    if (directory / "overseer-brief.md").exists():
        return None
    return [str(directory), info.st_dev, info.st_ino, info.st_birthtime]


def discover(cwds):
    roots_by_repo = {}
    for cwd in set(cwds):
        result = checkout(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel")
        paths = os.fsdecode(result.stdout).splitlines()
        if not result.returncode and len(paths) == 2:
            repo, root = paths
            roots_by_repo.setdefault(repo, set()).add(root)

    candidates = []
    for repo, roots in roots_by_repo.items():
        links = parent_links(repo)
        if not links:
            continue
        trees = linked_worktrees(repo)
        owners = {trees[root]: root for root in roots if root in trees}
        for path, branch in trees.items():
            parent = links.get(branch)
            if parent in owners and path not in roots and (identity := gitdir_identity(path)):
                candidates.append([repo, owners[parent], parent, path, branch, identity])
    return candidates


def process_cwds():
    result = run("/usr/sbin/lsof", "-w", "-nP", "-a", "-d", "cwd", "-u", str(os.getuid()), "-Ffn0")
    if result.returncode:
        raise RuntimeError("could not check process working directories")
    return [os.fsdecode(field[1:]) for field in result.stdout.split(b"\0") if field.startswith(b"n/")]


def remove(candidates, open_paths):
    occupied = set()
    for path in (*open_paths, *process_cwds()):
        if os.path.isabs(path):
            root = Path(path).resolve()
            occupied.add(root)
            occupied.update(root.parents)

    removed = []
    failed = []
    repos = {}
    for repo, owner, parent, path, branch, identity in candidates:
        if Path(path).resolve() in occupied or Path(owner).resolve() in occupied:
            continue
        if repo not in repos:
            repos[repo] = (linked_worktrees(repo), parent_links(repo))
        trees, links = repos[repo]
        if trees.get(path) != branch or links.get(branch) != parent or gitdir_identity(path) != identity:
            continue
        status = checkout(path, "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching", "--ignore-submodules=none")
        if status.returncode or status.stdout:
            continue
        result = run(WT, "-C", path, "remove", "--no-hooks", "--no-delete-branch", "--foreground", "--", path)
        if result.returncode:
            failed.append(branch)
        else:
            removed.append(branch)
    return {"removed": removed, "failed": failed}


def main():
    mode = sys.argv[1]
    data = json.load(sys.stdin)
    if mode == "discover":
        result = discover(data)
    elif mode == "remove":
        result = remove(data["candidates"], data["open_paths"])
    else:
        raise ValueError(mode)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
