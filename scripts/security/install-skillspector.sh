#!/usr/bin/env bash

set -euo pipefail

python_bin=$(command -v python)
uv pip install --system --python "$python_bin" --no-cache \
  'skillspector @ git+https://github.com/NVIDIA/SkillSpector.git@69d7d059da38160296b2311320ed4c72a9c3fdb6' # skillspector-version: v2.12.0

# uv can install this Git requirement despite its Requires-Python.
"$python_bin" - <<'PY'
from importlib.metadata import metadata
from platform import python_version
from packaging.specifiers import SpecifierSet

required = metadata("skillspector").get("Requires-Python")
current = python_version()
if required and not SpecifierSet(required).contains(current, prereleases=True):
    raise SystemExit(f"SkillSpector requires Python {required}; found {current}")
PY
