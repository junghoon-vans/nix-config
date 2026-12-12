#!/usr/bin/env python3
"""Collect explicit openai-codex catalog and compatibility declarations.

--fixture-dir reads CLIENT/SOURCE_PATH instead of the network. Its output carries
an unconditional NONPRODUCTION error so update-models.py cannot consume it.
Source failures are recorded per client; a successful exit means a report was
written, not that every client has static support evidence.
"""

import argparse
import ast
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import codex_discovery
import paseo_support
import urllib.error
import urllib.request


OMP_PATH = "packages/catalog/src/models.json"
OMP_COMPAT_PATH = "packages/catalog/src/compat/rules/providers/openai-codex.kdl"
HERMES_PATH = "hermes_cli/codex_models.py"
HERMES_METADATA_PATH = "agent/model_metadata.py"
PROVIDER = "openai-codex"
TIMEOUT = 15
MAX_BYTES = 16 * 1024 * 1024


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def model_ids(values):
    if (not isinstance(values, list) or not values
            or any(not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", v)
                   for v in values)):
        raise ValueError("expected non-empty explicit model ID list")
    if len(set(values)) != len(values):
        raise ValueError("duplicate model IDs")
    return sorted(values)


def parse_omp(text):
    """Compact catalog v1 ProviderRow/ModelRow IDs; no scanning of metadata.

    See the pinned packages/catalog/src/model-catalog-format.ts. Validate identity
    overrides in object nodes because the runtime spreads them over row IDs.
    Compat deltas do not affect model identity and are deliberately not decoded.
    """
    data = json.loads(text, object_pairs_hook=unique_object)
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("unsupported OMP compact catalog version")
    keys, nodes = data.get("keys"), data.get("nodes")
    shapes = data.get("booleanShapes")
    if (not isinstance(keys, list) or any(not isinstance(k, str) for k in keys)
            or len(set(keys)) != len(keys) or not isinstance(nodes, list)
            or not isinstance(shapes, list)):
        raise ValueError("invalid OMP catalog tables")

    def object_identity(ref):
        if (not isinstance(ref, list) or len(ref) != 1 or type(ref[0]) is not int
                or not 0 <= ref[0] < len(nodes)):
            raise ValueError("invalid OMP object reference")
        node = nodes[ref[0]]
        if (not isinstance(node, list) or len(node) != 4 or node[0] != 0
                or not isinstance(node[1], list) or len(node[1]) % 2
                or type(node[2]) is not int or not 0 <= node[2] < len(shapes)
                or not isinstance(node[3], list)):
            raise ValueError("invalid OMP object node")
        shape = shapes[node[2]]
        if not isinstance(shape, list):
            raise ValueError("invalid OMP boolean shape")
        identities = {}
        seen = set()
        for index in node[1][::2] + shape:
            if type(index) is not int or not 0 <= index < len(keys) or index in seen:
                raise ValueError("invalid or duplicate OMP property")
            seen.add(index)
        for index, value in zip(node[1][::2], node[1][1::2]):
            if keys[index] in {"id", "provider"}:
                if not isinstance(value, str):
                    raise ValueError("nonliteral OMP identity override")
                identities[keys[index]] = value
        if any(keys[index] in {"id", "provider"} for index in shape):
            raise ValueError("boolean OMP identity override")
        return identities

    providers = data.get("providers")
    if not isinstance(providers, list):
        raise ValueError("missing OMP provider rows")
    rows = []
    names = set()
    for row in providers:
        if (not isinstance(row, list) or len(row) != 3 or not isinstance(row[0], str)
                or row[0] in names):
            raise ValueError("invalid or duplicate OMP provider row")
        names.add(row[0])
        if row[0] == PROVIDER:
            rows.append(row)
    if len(rows) != 1:
        raise ValueError("missing explicit OMP openai-codex catalog")
    _, constants, models = rows[0]
    identity = object_identity(constants)
    if not isinstance(models, list):
        raise ValueError("invalid OMP model rows")
    ids = []
    for row in models:
        if not isinstance(row, list) or len(row) not in (2, 3):
            raise ValueError("invalid OMP model row")
        effective = {**identity, **object_identity(row[1])}
        if effective.get("id", row[0]) != row[0] or effective.get("provider", PROVIDER) != PROVIDER:
            raise ValueError("conflicting OMP model/provider identity")
        ids.append(row[0])
    return model_ids(ids)


def parse_omp_compat(text):
    """Read exact direct provider selectors and the dynamic discovery policy.

    This deliberately limited KDL reader accepts the packaged rule syntax only.
    Comments, nested selectors and property strings are not discovery evidence.
    Unknown lexical syntax fails closed instead of falling back to ID scanning.
    """
    token = re.compile(
        r'(?P<space>[ \t\r]+)|(?P<comment>//[^\n]*)|'
        r'(?P<block>/\*.*?\*/)|(?P<string>"(?:[^"\\]|\\.)*")|'
        r'(?P<symbol>[{};=\n])|(?P<bare>[A-Za-z0-9_#.+<>!*-][A-Za-z0-9_#.+<>!*/:-]*)',
        re.DOTALL,
    )
    tokens = []
    position = 0
    while position < len(text):
        match = token.match(text, position)
        if not match:
            raise ValueError("unsupported OMP compatibility rule syntax")
        position = match.end()
        kind, value = match.lastgroup, match.group()
        if kind in {"space", "comment", "block"}:
            if kind == "block" and "/*" in value[2:-2]:
                raise ValueError("nested KDL comments are unsupported")
            continue
        tokens.append((kind, value))

    position = 0

    def nodes(nested=False):
        nonlocal position
        result = []
        while position < len(tokens):
            kind, value = tokens[position]
            if value in {"\n", ";"}:
                position += 1
                continue
            if value == "}":
                if not nested:
                    raise ValueError("unbalanced OMP compatibility rules")
                position += 1
                return result
            if kind != "bare":
                raise ValueError("expected KDL node name")
            header = []
            while position < len(tokens) and tokens[position][1] not in {"{", "}", "\n", ";"}:
                header.append(tokens[position])
                position += 1
            children = None
            if position < len(tokens) and tokens[position][1] == "{":
                position += 1
                children = nodes(True)
            elif position < len(tokens) and tokens[position][1] == "}":
                raise ValueError("unterminated KDL node")
            result.append((header, children))
        if nested:
            raise ValueError("unclosed OMP compatibility rules")
        return result

    document = nodes()
    providers = [(header, children) for header, children in document if header[0][1] == "provider"]
    if len(providers) != 1:
        raise ValueError("expected one OMP compatibility provider")
    header, children = providers[0]
    if header != [("bare", "provider"), ("string", json.dumps(PROVIDER))] or children is None:
        raise ValueError("unexpected OMP compatibility provider")
    ids = set()
    dynamic = []
    for header, body in children:
        if header[0][1] == "dynamic-models-authoritative":
            if (len(header) != 2 or header[1] not in (("bare", "#true"), ("bare", "#false"))
                    or body is not None):
                raise ValueError("invalid OMP dynamic discovery policy")
            dynamic.append(header[1][1] == "#true")
            continue
        if header[0][1] != "models":
            continue
        if len(header) < 2 or body is None or any(kind != "string" for kind, _ in header[1:]):
            raise ValueError("unsupported OMP model selector")
        for _, literal in header[1:]:
            model = json.loads(literal)
            if "*" in model or "?" in model:
                continue
            model_ids([model])
            ids.add(model)
    if len(dynamic) > 1:
        raise ValueError("ambiguous OMP dynamic discovery policy")
    return sorted(ids), dynamic == [True]


def _hermes_assignment(text, name):
    """Read one unmodified top-level assignment without executing upstream code."""
    tree = ast.parse(text)
    assignments = []
    for statement in tree.body:
        if isinstance(statement, ast.AnnAssign):
            targets, value = [statement.target], statement.value
        elif isinstance(statement, ast.Assign):
            targets, value = statement.targets, statement.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            if len(targets) != 1:
                raise ValueError("aliased Hermes catalog assignment")
            assignments.append((targets[0], value))
    if len(assignments) != 1:
        raise ValueError(f"expected one literal {name} assignment")
    target, value = assignments[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == target.id and isinstance(node.ctx, (ast.Store, ast.Del)) and node is not target:
            raise ValueError("reassigned Hermes catalog")
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == target.id and isinstance(node.ctx, (ast.Store, ast.Del)):
            raise ValueError("mutated Hermes catalog")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == target.id:
            raise ValueError("method call on Hermes catalog; mutation ambiguous")
    return value


def parse_hermes(text):
    value = _hermes_assignment(text, "DEFAULT_CODEX_MODELS")
    if not isinstance(value, ast.List) or any(not isinstance(v, ast.Constant) or not isinstance(v.value, str) for v in value.elts):
        raise ValueError("Hermes catalog is not a literal string list")
    return model_ids([v.value for v in value.elts])


def parse_hermes_codex_metadata(text):
    """Exact Codex OAuth slugs recognized by Hermes, not its anonymous picker defaults."""
    value = _hermes_assignment(text, "_CODEX_OAUTH_CONTEXT_FALLBACK")
    if not isinstance(value, ast.Dict) or any(
        not isinstance(key, ast.Constant) or not isinstance(window, ast.Constant)
        or type(window.value) is not int or window.value <= 0
        for key, window in zip(value.keys, value.values)
    ):
        raise ValueError("Hermes Codex OAuth metadata is not a literal context-window table")
    return model_ids([key.value for key in value.keys])


def fetch(url):
    # Public pinned sources only: no credentials, account APIs, local caches or retries.
    request = urllib.request.Request(url, headers={"User-Agent": "static-model-support-collector"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        payload = response.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("source exceeds size limit")
    return payload.decode("utf-8")


def collect(root, fixture_dir=None, include_codex_discovery=False):
    evidence = {
        "schema_version": 1, "observed_at": datetime.now(timezone.utc).isoformat(),
        "sources": [], "errors": [],
    }
    if fixture_dir is not None:
        evidence["errors"].append("NONPRODUCTION: local fixture sources; not valid update evidence")
    for client, path, parse in (("omp", OMP_PATH, parse_omp), ("hermes", HERMES_PATH, parse_hermes)):
        row = None
        try:
            if client == "omp":
                pins = json.loads((root / "release-pins.json").read_text(), object_pairs_hook=unique_object)
                version = pins["omp"]["version"]
                if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
                    raise ValueError("invalid pinned OMP release version")
                revision = "v" + version
                pin_revision = revision
                repo = "can1357/oh-my-pi"
                if fixture_dir is None:
                    commit = json.loads(fetch(f"https://api.github.com/repos/{repo}/commits/{revision}"), object_pairs_hook=unique_object)
                    revision = commit["sha"]
            else:
                lock = json.loads((root / "flake.lock").read_text(), object_pairs_hook=unique_object)
                pin = lock["nodes"]["hermes-agent"]["locked"]
                if (pin["type"], pin["owner"], pin["repo"]) != ("github", "NousResearch", "hermes-agent"):
                    raise ValueError("unsupported Hermes source pin")
                repo, revision = "NousResearch/hermes-agent", pin["rev"]
                pin_revision = revision
            if not (fixture_dir is not None and client == "omp") and (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision)):
                raise ValueError("source revision is not a full commit SHA")
            url = f"https://raw.githubusercontent.com/{repo}/{revision}/{path}"
            if fixture_dir is not None:
                local = (fixture_dir / client / path).resolve()
                url = local.as_uri()
            row = {
                "provider": PROVIDER, "client": client, "revision": revision,
                "pin_revision": pin_revision,
                "url": url, "kind": "static-catalog" if fixture_dir is None else "nonproduction-fixture",
                "role": "support", "models": [],
            }
            evidence["sources"].append(row)
            text = local.read_text() if fixture_dir is not None else fetch(url)
            row["models"] = parse(text)
            if client == "omp":
                compat_url = f"https://raw.githubusercontent.com/{repo}/{revision}/{OMP_COMPAT_PATH}"
                compat_local = fixture_dir / client / OMP_COMPAT_PATH if fixture_dir is not None else None
                compat_text = compat_local.read_text() if compat_local is not None else fetch(compat_url)
                row["catalog_models"] = row["models"]
                row["compatibility_models"], row["dynamic_discovery"] = parse_omp_compat(compat_text)
                row["compat_revision"] = revision
                row["compat_url"] = compat_local.resolve().as_uri() if compat_local is not None else compat_url
                row["models"] = sorted(set(row["catalog_models"]) | set(row["compatibility_models"]))
                if fixture_dir is None:
                    row["kind"] = "static-catalog+compat"
            else:
                metadata_url = f"https://raw.githubusercontent.com/{repo}/{revision}/{HERMES_METADATA_PATH}"
                metadata_local = fixture_dir / client / HERMES_METADATA_PATH if fixture_dir is not None else None
                metadata_text = metadata_local.read_text() if metadata_local is not None else fetch(metadata_url)
                row["catalog_models"] = row["models"]
                row["metadata_models"] = parse_hermes_codex_metadata(metadata_text)
                row["metadata_url"] = metadata_local.resolve().as_uri() if metadata_local is not None else metadata_url
                row["models"] = sorted(set(row["catalog_models"]) | set(row["metadata_models"]))
                if fixture_dir is None:
                    row["kind"] = "static-catalog+codex-metadata"
        except (OSError, ValueError, KeyError, TypeError, SyntaxError, RecursionError) as error:
            message = f"{client}: static source unavailable or ambiguous: {error}"
            evidence["errors"].append(message)
            if row is not None:
                row["error"] = message
    omp = next((row for row in evidence["sources"] if row["client"] == "omp"), None)
    try:
        if omp is None or omp.get("error"):
            raise ValueError("pinned external OMP support evidence unavailable")
        if fixture_dir is None:
            paseo = paseo_support.collect(root, fetch)
        else:
            paseo = {
                "provider": PROVIDER, "client": "paseo", "revision": "NONPRODUCTION",
                "pin_revision": "NONPRODUCTION", "kind": "nonproduction-fixture",
                "role": "support", "url": fixture_dir.resolve().as_uri(),
            }
        paseo["omp_revision"] = omp["revision"]
        paseo["models"] = list(omp["models"])
        evidence["sources"].append(paseo)
    except (OSError, ValueError, KeyError, TypeError) as error:
        evidence["errors"].append(f"paseo: static transport unavailable or ambiguous: {error}")
    if include_codex_discovery:
        try:
            evidence["codex_discovery"] = codex_discovery.collect(
                lambda url: json.loads(fetch(url), object_pairs_hook=unique_object)
            )
        except (OSError, ValueError, KeyError, TypeError) as error:
            # Unavailable discovery evidence must not block statically supported changes.
            evidence["codex_discovery"] = {"error": str(error)}
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--fixture-dir", type=Path, help="NONPRODUCTION: local CLIENT/SOURCE_PATH inputs; disables network")
    parser.add_argument("--codex-discovery", action="store_true",
                        help="collect the public Codex release catalogue for opt-in PR validation")
    args = parser.parse_args()
    if args.fixture_dir and args.codex_discovery:
        parser.error("--fixture-dir disables network; cannot combine it with --codex-discovery")
    evidence = collect(args.root, args.fixture_dir, args.codex_discovery)
    args.output.write_text(json.dumps(evidence, indent=2) + "\n")
    for error in evidence["errors"]:
        print(error)


if __name__ == "__main__":
    main()
