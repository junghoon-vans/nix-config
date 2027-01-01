#!/usr/bin/env bash

set -euo pipefail

python_bin=$(command -v python)
uv pip install --system --python "$python_bin" --no-cache \
  'skillspector @ git+https://github.com/NVIDIA/SkillSpector.git@507556b02a3025923859f9e6bc3b539d46ef8c4e' # skillspector-version: v2.14.0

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
