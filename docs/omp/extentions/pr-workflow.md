# Share a pull request in Slack from OMP

After activating the [OMP configuration](../../omp.md), start a new trusted OMP session in your repository. Run `/pr-workflow` once to choose where reviews go. No repository is shared until you configure a route.

## Start with one repository

1. Run `/pr-workflow` or `/pr-workflow example/api`. Check the repository at the top of the form.
2. Choose **Override repository settings** to set a different channel or templates. Paste a Slack channel link such as `https://company.slack.com/archives/C0123456789`. A workspace-specific link supplies both the workspace and channel. For a channel ID or `app.slack.com` link, enter the workspace URL separately.
3. Choose the approved Slack MCP server if it uses a custom name. If no Slack MCP is configured, you can explicitly allow Ego Lite for the specified workspace. Sign in to Slack there first. A broken or disconnected MCP does not trigger a browser retry.
4. Leave the templates blank for the default wording and save. Saving does not send a test message.

## Daily use

- **New PR:** Ask OMP to “Open a PR for this branch using GitHub MCP.” Successful creation through GitHub MCP `create_pull_request` or OMP `github pr_create` prompts the agent to share it. You do not need to run the setup command again.
- **Existing PR:** Ask “Share https://github.com/example/api/pull/42 in Slack.” Use this for PRs opened on the web, with `gh pr create`, or before setup. Draft, closed, and merged PRs are ineligible.
- **Automatic re-review:** A successful `pr_monitor reply` prompts the agent to assess the review batch, regardless of reply wording or language. The extension checks the new GitHub head with `gh pr view` and requires the original Slack thread. The agent compares the feedback with the pushed changes and checks before requesting re-review. Acknowledgements, declined-only replies and unrelated pushes do not justify a request.
- **Manual re-review:** If `gh` could not verify the head or the agent skipped an uncertain case, ask “Request re-review in the original Slack thread.” A previously claimed head is not posted a second time.

## Set defaults and exceptions

`/pr-workflow org example` sets an organization default. `/pr-workflow owner example-person` covers repositories under a personal account. Both can affect private repositories. Before enabling a broad default, use `/pr-workflow example/private-repo` and choose **Never share this repository** for exceptions.

Repository fields override account defaults individually. To change only previews, keep **Use organization default** under **Routing** and choose **Hide link previews** or **Keep Slack defaults** under **Link previews**. This applies to PR shares and re-review requests without changing the inherited channel or templates. To clear the preview override, select **Follow organization setting** under **Link previews**. Clear the channel in the account form to remove that default while keeping explicit repository settings.

## Customize the message

Edit `~/.config/omp-pr-workflow/routes.json` for member IDs and Jira settings. If set, `XDG_CONFIG_HOME` replaces `~/.config`; `OMP_PR_WORKFLOW_CONFIG` overrides the whole path with an absolute filename. Keep these files local, outside the repository.

```json
{
  "example/*": {
    "workspace": "https://company.slack.com",
    "channel": "C0123456789",
    "mentions": ["U0123456789"],
    "jiraBaseUrl": "https://example.atlassian.net",
    "templates": {
      "share": { "file": "templates/pr-share.md" },
      "request_rereview": "{{description}}\nPlease re-review {{pr_url}}"
    }
  },
  "example/api": { "mentions": [] },
  "example/private-repo": null
}
```

Create `templates/pr-share.md` next to the routes file. In the form, use `file: templates/pr-share.md` instead of typing the template inline.

```md
{{mentions}}
{{description}}
{{pr_url}}
{{jira_url}}
```

The agent supplies a one- or two-line summary. `mentions` contains Slack member IDs, not display names; `[]` suppresses inherited mentions. Jira uses an explicit issue URL, then a unique issue link in the PR body, then a single branch key such as `API-42` with `jiraBaseUrl`. Ambiguous or absent tickets leave the standalone Jira line out. You can also use `{{repo}}`, `{{pr_number}}`, and `{{head_sha}}`.

## If nothing was posted

- Check the route, session trust, PR state, and sender access. A missing Markdown file or unknown variable blocks delivery rather than falling back to another template.
- For the OMP shell bridge, use `mcp-github create_pull_request OWNER REPO ...` with positional owner and repository and unfiltered JSON output. Without `gh` authentication, ask the agent to run `mcp-github pull_request_read get OWNER REPO NUMBER` immediately before sharing. The matching read is usable once for 30 seconds and never sends a message by itself.
- If the sender timed out, inspect Slack before retrying. The extension keeps local reservations and receipts in `~/.local/state/omp-pr-workflow/` (or under `XDG_STATE_HOME`). A pending reservation prevents a second send. Do not delete it just to bypass the check.
