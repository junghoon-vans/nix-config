---
name: nix-update-ci-review
description: >-
  Reviews recurring dependency-update CI failures in nix-config: scheduled updater jobs, Dependabot flake PRs, APM frozen deployment, and Hermes/OMP runtime compatibility. Use for “최근 업데이트 CI 에러”, “업데이트 PR 검토”, dependency bump validation, or preventing repeat updater failures. Not for model selection or live workstation activation.
---

# Nix update CI review

Use this skill from the nix-config checkout for a recent-failure survey, a failed automation PR, a compatibility review before a bump, or a recurrence-prevention change. Use `omp-paseo-model-tuning` for model selection, `gh-fix-ci` for unrelated GitHub PR checks, and the repository activation procedure for live deployment.

- Treat scheduled update generation and candidate PR validation as separate gates. A green updater can publish a candidate whose PR checks fail; a failed matrix member does not invalidate unrelated candidates.
- Judge the cause from the failing test or command, not the last error line. Nix cache warnings and aggregate failures can precede a deterministic runtime error.
- Keep protection checks enabled. A frozen install changing an edited skill, or accepting a receipt from a different installation or directory, is not a successful upgrade.

## 1. Scope the failure

Entry: a review request, run URL, or PR number.

1. Read the repository rules and use `skill://gh-cli`. Compare recent runs of `update-dependencies.yml`, `update-models.yml`, `validate.yml` and, when relevant, `dependabot-automerge.yml` or Dependabot Updates. For a PR, record its current head SHA and check rollup with `gh pr view`; for a scheduled run, record the run's head and job results with `gh run view`.
2. Get failed job logs with `gh run view RUN_ID --log-failed`. For Nix builders, read the emitted derivation logs as well as the last-lines excerpt; errors earlier in the suite may not appear in the excerpt. Never copy tokens or machine-local state into reports.
3. Match each active failure to the exact candidate revision/version using the PR diff, `flake.lock`, `release-pins.json`, or the isolated updater job. Record missing evidence rather than guessing.

Exit: a list of failing jobs with run links, exact candidate pins, and the first actionable error for each.

## 2. Review the compatibility boundary

Entry: the candidate and failure are identified. Route by evidence, not by the PR title.

| Failure | Evidence and repair gate |
| --- | --- |
| Darwin release mismatch | Run `python3 -B scripts/validation/check-darwin-release-refs.py`. Compare the root Nixpkgs, nix-darwin, and Home Manager release refs (`flake.nix` and `flake.lock`). Do not disable upstream version checks to make a mismatched lock evaluate. |
| APM frozen or receipt failure | Compare the pinned and candidate APM in the isolated check in `scripts/apm/check.sh`. Verify valid reinstall, edited-file preservation, and refusal without writes for mismatched ownership. Check upstream receipt schema and selector changes before changing expectations. Keep an unsafe candidate out of the deployed pins. |
| Hermes import/registration failure | Compare the tagged upstream implementation with `tests/hermes/test_packaged_runtime.py`. Prefer supported entry points; retain coverage of real MCP allowlists, provider routing, removed-option refusal, and actual packaged tool exposure. Verify any Darwin pnpm hash correction against the exact Hermes revision. |
| OMP ACP prompt/retry failure | Use the packaged loopback fixture in `tests/hermes/test_packaged_runtime.py` and inspect child diagnostics, request counts, and candidate protocol changes. Separate a fixture contract change from a production routing break. Do not use real provider credentials or paid inference in CI. |
| Other | Find the first failed step, compare the precise candidate with the known-good pin, and reproduce through the narrowest existing consumer check. Separate transient infrastructure errors from repeatable regressions. |

Example: `update dependencies` is red, but only `fixed-releases (apm)` failed and the Hermes updater is green. Report APM generation as failed and inspect the Hermes PR's `validate` separately; do not claim the Hermes candidate passed runtime validation.

Exit: each failure has a verified fix, or a named blocker with the current good pin preserved. Prefer a targeted regression gate or better boundary diagnostics over suppressing a check or increasing retries.

## 3. Verify and hand off

Entry: the review is complete or a final repair diff is ready.

1. For repairs, follow the repository's final-tree checks: diff review, `git diff --check`, doc-version guard, `make check`, and the applicable both-host Nix evaluations/builds, packaged Hermes runtime, or isolated APM check. A passing narrow check does not replace one of these gates.
2. Do not push, merge, close automation PRs, dispatch workflows, or activate macOS merely to review. When publication is requested, use a repair branch, verify the published SHA and CI status, and do not rewrite bot-owned branches. A task-branch updater dispatch is preview-only; it does not prove scheduled `main` ran.
3. Report exact checks run and outcomes; distinguish local builds, pending remote checks, and live activation. Name any superseded bot PRs and user-only actions (such as merge approval or explicit workstation activation). If no user action is needed for CI, say so.

Exit: a reader can find each failure or repair by URL/SHA, tell whether it was verified, and know what action remains.
