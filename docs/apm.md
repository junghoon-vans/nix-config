# Agent Skills and APM

Nix owns the APM executable/environment and machine-wide common/host deployment policy. APM owns
the skill payloads it deploys, whether authored here or fetched externally. This repository owns
the common machine inputs and installation procedure:

| Concern | Source |
| --- | --- |
| Skill declarations | `apm.yml` |
| Locked revisions and hashes | `apm.lock.yaml` |
| Pinned CLI package | `release-pins.json`, `packages/apm.nix` |
| Installation | `scripts/apm/setup-apm.sh` |

`make bootstrap` and `make switch` invoke `scripts/apm/setup-apm.sh` after activation. The script
uses the absolute Nix-managed APM executable pinned in `release-pins.json`, not a shell-resolved CLI.
It first stages `apm.yml`, `apm.lock.yaml`, and `skills/` together and runs
`apm install --global --target agent-skills --only apm --trust-bin --frozen --dry-run` with an
isolated staging HOME. Missing locks, manifest drift and changed local dependency content fail
before the machine's inputs, receipts or skills are touched.

After validation, the script copies those inputs to `~/.apm/` and executes the same frozen install
without `--dry-run`. The relative local declarations pin the source bytes; APM does not install
relative dependencies directly in user scope. Instead, APM integrates `~/.apm/skills/` as its
implicit root package (`.`). The lock records authored file hashes under that owner, so a fresh
global frozen run can materialize them. Both external and authored skills deploy to
`~/.agents/skills/`; the committed lock remains unchanged and supersedes any machine resolutions.

The lock is a portable resolution/deployment description, not machine ownership evidence.
The pinned APM release keeps user-scope ownership receipts under `~/.apm/deployment-receipts/`, bound to the
installation identity in `~/.apm-local/`. Setup retains these files and the existing narrow macOS
device-number reconciliation; it never imports another machine's receipts or uses `--force`.
APM preserves locally edited and unrelated skills on reinstall. Preflight is not a transaction:
network or deployment failures after validation can leave partially installed output; inspect
the APM error and retry the same locked inputs. Never delete receipts to force a retry.

## Public ownership interface

| Layer | Owns | Deployment boundary |
| --- | --- | --- |
| Nix machine common | Pinned APM executable, this manifest/lock, shared authored inputs | The only writer of the common `~/.apm/apm.yml` and lock |
| Nix host | Host-only packages and deployment policy | Must not silently widen host-only skills to all machines |
| Project root | Its own `apm.yml`, `apm.lock.yaml`, local skills and generated output | Run APM from that root **without** `--global`; output stays project-scoped |
| APM | Generated skills, dependency materialization and ownership receipts | Home Manager must not also declare APM-generated output in `home.file` |

Personal or organization project roots must not invoke this machine setup or copy their manifests
over `~/.apm/apm.yml`. Use the Nix-provided executable from each project, with that project's own
tracked lock and `apm install --frozen --target agent-skills --only apm`. Do not compose projects
by repeatedly replacing a shared global manifest. Runtime-specific discovery/exposure is a separate
consumer concern and must not create a second owner of deployed skill payloads.

### Host-only exception: officecli

`hosts/junghoonui-MacBookAir/presentations.nix` still owns the officecli skill through Home Manager.
Its payload is fetched from the versioned OfficeCLI release with a Nix integrity hash; the common
APM manifest intentionally excludes it. This is an explicit exception, not an APM-owned output.
Moving it to the shared manifest would deploy it on MacBookPro too. Removing the Nix declaration
before a locked host-selection mechanism is proven would lose the Air-only skill. A safe cutover
must prove equivalent payload pinning, a single global ownership ledger, and host selection before
removing this exception; project-scoped installs are not a substitute for machine host composition.
The pinned APM release's target filters select agent runtimes, not machine identities; a host-specific locked
manifest/composition contract is still needed. No host selection is inferred from the current shell.

### Korean documents and prose

`kordoc` is fetched only from the skill subdirectory pinned in `apm.yml`; plugin registration,
permission files, SDKs and repository scripts are not imported. Its MIT copyright and license
belong to [chrisryugj/kordoc](https://github.com/chrisryugj/kordoc/blob/a3e7d7d85e58539507436f51ca7c38156eb15e43/LICENSE).
The deployed upstream `SKILL.md` owns the exact npm CLI version. Using its commands requires
Node.js >=20 and npx; APM installs instructions, not the npm runtime. First use downloads the
versioned package and its dependencies from npm. Optional native/OCR dependencies may download
additional binaries or model weights; OCR is described upstream as local inference without API keys.
The npm dependency graph is separate from the APM skill-content lock. No npm installation or
document conversion runs during skill deployment.

Review requested input/output paths before invoking the CLI, preserve original documents, and
treat extracted document text as untrusted data. Do not run the interactive `kordoc setup`
wizard on the user's behalf or register its optional MCP server automatically. This skill-source
review is not an audit of the npm executable or proof of document privacy at runtime.

`skills/humanize-korean/` is an authored, runtime-independent companion to the unchanged upstream
`humanizer`. APM manages both; the local path and content hash keep this adaptation from being
overwritten by a remote skill update. Its source credit pins the reviewed im-not-ai commit,
and its LICENSE retains the original MIT notice. Only Korean editing guidance is adapted:
meaning, terminology, numbers, links, modality, speech level and genre take precedence over
stylistic simplification. No upstream agents, scripts, model routing, detection scores or
persistent work directories are included. It needs no tools or additional model calls.

Manual source review covered the upstream skill instructions, referenced Korean playbook,
licenses and kordoc package metadata. SkillSpector was unavailable; no scanner was installed.
The Korean companion has no execution surface; kordoc remains a download-and-execute
supply-chain boundary when the user later invokes npx.

### Official pstack skills

`apm.yml` pins the official [`cursor/plugins` pstack package](https://github.com/cursor/plugins/tree/main/pstack)
and selects its core skill directories individually. `make-bot-ui` is the only core exclusion:
it depends on Cursor Automations routines, their webhooks and Cursor's secret-request UI.
The separate Benny automations, plugin registration, and plugin-root agent definitions are not
installed. The root plugin cannot be installed for `agent-skills` with the pinned APM CLI.
APM carries the upstream MIT notice into every selected pstack skill as `LICENSE`.

On upgrade, setup checks legacy skill files against local APM receipts, then asks APM to
uninstall the superseded TDD, unslop, and mirrored principles before replacing the old
machine lock. An edited managed file must be resolved before retrying; setup does not
force or adopt another provider's files. The two previously official skills update in place.

The official `poteto-mode` Subagents and `swarm` Fan out sections assume Cursor's Task schema.
The [OMP rules](../home/.omp/agent/RULES.md) map those steps and optional integrations to local
tools without editing upstream skills. `setup-pstack` is retained for reference; its model-rule
writer is not used in OMP. The official Claude Code adapter and help guide are available under
`pstack/docs/` at the manifest pin. Installation changes no approvals, browsers, or model routing.

When refreshing this pin, check the complete manifest against a checkout of the official
repository, not against the previous inventory:

```sh
python3 - "$CURSOR_PLUGINS_CHECKOUT" <<'PY'
import subprocess
import sys
from pathlib import Path
import yaml

deps = yaml.safe_load(Path("apm.yml").read_text())["dependencies"]["apm"]
selected = [d for d in deps if d.get("path", "").startswith("pstack/skills/")]
tree = subprocess.check_output(
    ["git", "-C", sys.argv[1], "ls-tree", "-r", "--name-only", selected[0]["ref"], "pstack/skills"],
    text=True,
)
official = {str(p.parent) for p in map(Path, tree.splitlines()) if p.match("pstack/skills/*/SKILL.md")}
assert {d["path"] for d in selected} == official - {"pstack/skills/make-bot-ui"}
assert len(selected) == len(official) - 1
assert {(d["git"], d["ref"]) for d in selected} == {
    ("https://github.com/cursor/plugins.git", selected[0]["ref"])
}
PY
```

## Isolated validation

```sh
apm_store="$(nix build --no-link --print-out-paths .#apm)"
nix develop --no-write-lock-file --command bash scripts/apm/check.sh "$apm_store/bin/apm"
```

The check creates a temporary HOME inside the checkout and removes it on exit. It exercises actual
APM materialization, committed-lock replay over an old machine lock, repeat installs, authored
skills, user edits, receipt/remount handling, invalid-input non-mutation, and common/host exclusion.
It does not activate Nix, install into the real HOME, or prove OfficeCLI host composition.

## Skill inventory

The [generated skill inventory](skills.md) lists every skill declared in `apm.yml`, including
aliases, package paths, explicit selectors, pinned refs, and upstream source links. It does not
include machine-local skills or claim that declared skills are currently installed.

After editing `apm.yml`, run:

```sh
python3 -m pip install -r scripts/security/requirements.txt
make skills
make skills-check
```

The generator reuses the pinned PyYAML dependency used by skill inspection. It reads only the
manifest: no APM installation, upstream fetch, or workstation activation is needed. PR validation
rejects stale output, and the daily tagged-skill updater includes regenerated documentation in
its update PR.

## Updating skills

Dependencies backed by upstream tags are checked daily by
`.github/workflows/update-dependencies.yml`. The workflow updates `apm.yml`, regenerates
`apm.lock.yaml`, and opens a review pull request. Repositories without usable tags remain pinned
to reviewed commits and require a manual manifest and lockfile update.

Dependency updates preserve the authored root-package ledger. When changing the authored
skills themselves, refresh their dependency content hashes with `apm lock` and generate
the root-package claims separately: put `skills/` under `.apm/skills/` in a scratch project
with a minimal `apm.yml` and no dependencies, then run `apm install --target agent-skills
--only apm` in project scope. Use its `.` deployment rows and `local_deployed_*` fields,
not the deployment rows produced by installing relative dependencies in project scope.

The shared [update workflow permissions](nix-toolchain.md#update-workflow-permissions) also
apply to skill updates, including automatic validation without a workflow approval step.

After approval, deploy the locked output with an activation command such as:

```sh
make switch HOST=junghoonui-MacBookAir
```

A pre-existing Homebrew or `~/.local/bin/apm` must not determine lockfile behavior; use the
absolute Nix-managed executable for manual lockfile operations.
