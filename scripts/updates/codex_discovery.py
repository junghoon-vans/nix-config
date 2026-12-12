"""Public Codex catalogue evidence, separate from pinned client support."""

import re


_API = "https://api.github.com/repos/openai/codex"
_RAW = "https://raw.githubusercontent.com/openai/codex"
_PATH = "codex-rs/models-manager/models.json"
_TAG = re.compile(r"rust-v[0-9]+\.[0-9]+\.[0-9]+")
_SHA = re.compile(r"[0-9a-f]{40}")
_SLUG = re.compile(r"[a-z0-9][a-z0-9.-]*")


def collect(fetch_json):
    """Read listed slugs from the immutable commit of the latest stable release."""
    release = fetch_json(f"{_API}/releases/latest")
    tag = release["tag_name"]
    if release["draft"] is not False or release["prerelease"] is not False or not _TAG.fullmatch(tag):
        raise ValueError("expected a stable Codex release")
    revision = fetch_json(f"{_API}/commits/{tag}")["sha"]
    if not _SHA.fullmatch(revision):
        raise ValueError("expected a full Codex commit SHA")
    url = f"{_RAW}/{revision}/{_PATH}"
    rows = fetch_json(url)["models"]
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("visibility"), str)
        or not isinstance(row.get("slug"), str) or not _SLUG.fullmatch(row["slug"])
        for row in rows
    ):
        raise ValueError("invalid Codex catalogue rows")
    source = {"tag": tag, "revision": revision, "url": url,
              "models": sorted(row["slug"] for row in rows if row["visibility"] == "list")}
    validate(source)
    return source


def validate(source):
    """Validate the provenance and exact slugs in a collected evidence record."""
    tag, revision, url, models = (source[key] for key in ("tag", "revision", "url", "models"))
    if (not _TAG.fullmatch(tag) or not _SHA.fullmatch(revision)
            or url != f"{_RAW}/{revision}/{_PATH}"):
        raise ValueError("invalid Codex catalogue provenance")
    if (not isinstance(models, list) or not models
            or any(not isinstance(model, str) or not _SLUG.fullmatch(model) for model in models)
            or len(set(models)) != len(models)):
        raise ValueError("expected unique, exact Codex catalogue slugs")
    return set(models)
