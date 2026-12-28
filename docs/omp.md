# Oh My Pi

Nix installs the pinned OMP release from `modules/omp.nix`. Home Manager deploys the agent support
files from `home/.omp/agent/` to `~/.omp/agent/`; Zed invokes
`/run/current-system/sw/bin/omp acp`.

See [PR workflow: share and request re-review in Slack](omp/extentions/pr-workflow.md) for setup and daily use.

## Shared and machine-local settings

The repository owns shared settings in `home/.omp/agent/config.yml`. The packaged executable
prepends its immutable store copy to `PI_CONFIG_FILES` for both interactive and ACP sessions.
OMP owns the writable `~/.omp/agent/config.yml`; Home Manager must not symlink that path into
`/nix/store`, because OMP resolves its target before creating a sibling native lock file.
Machine paths, credentials, and other workstation-specific values must not be committed.

On the next approved activation, Home Manager removes its old managed `config.yml` symlink.
OMP can then create a regular user-owned file on its next settings write; authentication and
local overlays are unchanged. No manual deletion or `sudo omp` is needed. Shared overlay keys
take precedence over global and project settings; use a later overlay or `--config` to override
them. Undeclared settings remain writable in the global file.

The managed shell config automatically adds this optional OMP overlay when the file exists:

```text
~/.omp/agent/config.local.yml
```

OMP reads it through the official `PI_CONFIG_FILES` setting. No file is created by activation, so
each machine opts in by creating only the settings it needs. For example, a checkout-specific
skill directory can differ between laptops:

```yaml
skills:
  customDirectories:
    - /absolute/path/on/this/machine/onbloc-meta/.agents/skills
```

Start a new shell and inspect the effective behavior by opening OMP from a nested repository and
reading a known skill:

```text
skill://pr-contribution-standards
```

The shell appends the local overlay to an existing `PI_CONFIG_FILES` path list and avoids adding it
twice in child shells. OMP loads later overlays with higher precedence. Map keys augment or
override shared settings; lists such as `skills.customDirectories` should be treated as replacing
the shared list.

If `~/.omp/agent/config.local.yml` does not exist, the shell leaves `PI_CONFIG_FILES`
unchanged. Once registered, an invalid or later-removed overlay is an OMP startup error; open a
new shell after fixing or removing the environment entry.

This automatic registration applies to OMP processes launched from the managed interactive shell.
GUI applications do not source `.zshrc`; a GUI launcher must pass `PI_CONFIG_FILES` itself or add
the same overlay with its OMP launch arguments.

## Skill ownership

APM owns the shared skills under `~/.agents/skills`. Project-local `.agents/skills/` and
APM project installs remain project-scoped.

`skills.customDirectories` scans one directory level (`*/SKILL.md`). Point it at the directory
containing the individual skill directories, not at a skill itself. Exposing a large project skill
directory makes every valid skill below it available and may shadow another provider's skill with
the same name; use a small local bridge directory when only selected skills are required.

## Model routing

`home/.omp/agent/config.yml` owns daily, planning, review, security, worker, and
deep model roles and their effort levels. Paseo's saved profiles and provider
default in `home/.paseo/config.json` must match the corresponding OMP roles.

Before deploying a model change, confirm that the pinned OMP release in
`release-pins.json` supports the exact selector in the configuration and that
`omp models openai-codex --json` lists it for the account. Older clients can
hide models that Codex grants access to. Discovery and a successful Nix build
do not prove inference access; verify the selected model in an actual session
before relying on the routing.

## Updating OMP

Update `ompRelease` in `modules/omp.nix` together with its Apple Silicon artifact URL and SRI hash.
Build both hosts and run `omp --version` from the resulting configuration before activation.
