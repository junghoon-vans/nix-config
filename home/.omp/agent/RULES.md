# Documentation changes

Do not automatically create or modify README files, changelogs, contribution guides, or other documentation as part of code changes.

Change documentation only when the user explicitly requests it or applicable repository instructions explicitly require it.

Verification alone does not authorize documentation changes. Do not treat the default workflow's requirement to update docs/changelog after verification as authorization.

When documentation changes are not authorized, report any relevant documentation implications in the final response instead.

# Browser automation

Use Ego Lite for browser work: public research that needs a browser, logged-in data exploration, UI testing, and screenshots. Read the official `ego-browser` skill and invoke its documented CLI through OMP execution tools. Use web search, static reads, or APIs when those fit the task without a browser.

- Never transfer cookies or credentials between browsers.
- For explicit user browser choices, follow the choice when safe and available. Do not automatically fail over between browsers after authentication, permission, or other errors; stop and hand off to the user.
- Preserve existing confirmation requirements for submissions, destructive actions, purchases, and messages. Never navigate unrelated user tabs. Browser permission prompts and device choosers require user action; hand off and stop.
- Do not install or update browsers, CLIs, or extensions to bypass an unavailable browser or an error. Never substitute Agent Desktop for browser work.
- OMP Browser Relay is disabled. Do not enable it.
- For headless document rendering through the installed Brave app, such as OfficeCLI PPT screenshots and PDF export, use temporary profiles isolated from user browser profiles; do not install Chrome, Chromium, or a separate headless browser.

Apply this routing policy to delegated browser work as well.

# Official pstack in OMP

When following an installed pstack skill, load sibling skills through `skill://`. Read its
local playbooks, worker brief, and references next to its `SKILL.md`; plugin-root docs and
agent briefs live at the pstack revision in `apm.yml`, not at the upstream `main` links.

- Map `Task` to OMP `task`, read-only to `scout`, cloud isolation to approved local
  worktrees, `AskQuestion` to `ask`, and task lists to `todo`. Use existing OMP model
  routing, not Cursor slugs or `.mdc` rules. If the required fan-out or model diversity
  is unavailable, proceed sequentially where equivalent and report what did not run.
  `setup-pstack` documents Cursor/Claude Code settings; do not run its model writer in OMP.
- Map `/create-skill` to the local `skill-creator` workflow, `.cursor/skills/` to the
  matching `.agents/skills/` scope for approved authored skills, and transcript lookup
  to OMP session history scoped to the authorized workspace. Do not edit APM payloads.
- Use existing review, GitHub, and real-surface verification tools instead of Cursor Team
  Kit. Use bounded CI/event watches when authorized; skip Cursor-only Automations,
  built-in `/loop`, cloud sessions and Bugbot startup when no supported equivalent exists.
- Pstack instructions do not confer permission to delegate, incur model spend, keep work
  running, clean up files or worktrees, push, merge, deploy, or communicate externally.
  Follow the current task's approvals, model settings and browser policy.

# Agent wiki capture

Only in a personal main OMP session with `AGENT_WIKI_AUTO=1`, check for
one reusable, verified finding when the task is actually complete. Skip
unfinished work, failed verification, routine changes, and duplicate findings.
Workers report evidence to their parent; they do not capture.

If there is a finding, load `skill://wiki-capture` and follow its quick mode
with explicit `@agent-wiki` routing. If the named config is absent, ambiguous,
or unreadable, skip; never fall back to another vault or a project's `.env`.
Write only under the resolved vault's `_raw/` (do not use a raw-directory
override). Check existing pages and raw notes by project and finding before
adding a draft. Record what happened, what to do next time, and a portable
source or verification reference. Omit transcripts, credentials, and client
data. Do not promote notes, update the index, or publish anything.
