import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { randomUUID } from "node:crypto";
import { link, mkdir, open, readdir, readFile, realpath, rename, rm, stat, unlink, writeFile } from "node:fs/promises";
import { Database } from "bun:sqlite";
import { homedir } from "node:os";
import { dirname, isAbsolute, join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const prPattern = /^https:\/\/github\.com\/([\w][\w-]*\/[\w.-]+)\/pull\/([1-9]\d*)$/;
const headPattern = /^[0-9a-f]{40}$/;
const channelPattern = /^[CG][A-Z0-9]+$/;
const teamPattern = /^T[A-Z0-9]+$/;
const clientPathPattern = /^\/client\/(T[A-Z0-9]+)\/([CG][A-Z0-9]+)\/?$/;
const timePattern = /^\d+\.\d{6}$/;
const messageType = "nix-config.pr-workflow";
const guidanceType = `${messageType}.creation-guidance`;
const descriptionPromptLimit = 3000;
const defaultTemplates = {
  share: "PR for review: {{pr_url}}",
  request_rereview: "Please take another look: {{pr_url}}",
};

type PullRequest = { repo: string; number: string; url: string };
type Claim = { ticket: string; channel: string; head: string; threadTs?: string; workspace?: string; transport: "mcp" | "ego"; prepared?: true };
type Delivery = Claim & { prUrl: string; message: string; browserUrl?: string; mcpServer?: string; hideLinkPreviews: boolean };
type Receipt = { channel: string; ts: string; head: string; workspace?: string; permalink?: string };
type Template = string | { file: string };
type Route = {
  channel?: string;
  workspace?: string;
  slackTeamId?: string;
  slackTeamWorkspace?: string;
  mcpServer?: string;
  egoFallback?: boolean;
  hideLinkPreviews?: boolean;
  mentions?: string[];
  shareMentions?: string[];
  rereviewMentions?: string[];
  jiraBaseUrl?: string;
  descriptionPrompt?: string;
  templates?: Partial<Record<keyof typeof defaultTemplates, Template>>;
};
type Routes = Record<string, Route | null>;

function pullRequest(url: string): PullRequest | undefined {
  const match = prPattern.exec(url);
  if (!match) return;
  const [, slug, number] = match;
  if ([".", ".."].includes(slug.split("/")[1])) return;
  const repo = slug.toLowerCase();
  return { repo, number, url: `https://github.com/${repo}/pull/${number}` };
}

function ghCreateReceipt(output: string): PullRequest | undefined {
  let pr: PullRequest | undefined;
  let inHint = false;
  for (const line of output.split(/\r?\n/)) {
    if (!line.trim()) continue;
    if (/^hint:(?: |$)/.test(line)) {
      inHint = true;
      continue;
    }
    const candidate = pullRequest(line.trim());
    if (candidate) {
      if (pr || line !== line.trim()) return;
      pr = candidate;
      inHint = false;
    } else if (!inHint || !/^[ \t]/.test(line)) {
      return;
    }
  }
  return pr;
}

async function readJson<T>(path: string): Promise<T | undefined> {
  try {
    return JSON.parse(await readFile(path, "utf8")) as T;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }
}

function decisionPath(dir: string, slot: string, claim: Claim): string {
  const id = claim.ticket.split("/").at(-1);
  if (!id || !/^[0-9a-f-]{36}$/.test(id)) throw new Error("Invalid delivery ticket.");
  return join(dir, `${slot}.${id}.started`);
}

async function activeClaim(dir: string, slot: string, path: string) {
  let claim = await readJson<Claim>(path);
  while (claim?.prepared) {
    const decision = decisionPath(dir, slot, claim);
    const marker = await stat(decision, { throwIfNoEntry: false });
    if (!marker?.isDirectory()) return { claim, decision, marker };
    const next = await readJson<Claim>(join(decision, "next.json"));
    if (!next) return { claim, decision, marker };
    claim = next;
  }
  return { claim, decision: undefined, marker: undefined };
}

async function hasDeliveryMarker(dir: string, slot: string): Promise<boolean> {
  // Superseded claims use directories as redirects, not as evidence of a send.
  return (await readdir(dir, { withFileTypes: true })).some(entry =>
    !entry.isDirectory() && entry.name.startsWith(`${slot}.`) && entry.name.endsWith(".started"));
}

async function readRoutes(path: string): Promise<Routes> {
  const routes = await readJson<Routes>(path);
  if (routes === undefined) return {};
  if (!routes || typeof routes !== "object" || Array.isArray(routes)) throw new Error("Expected a JSON object.");
  return routes;
}

async function saveRoute(path: string, key: string, previous: Route | null | undefined, route: Route | null | undefined): Promise<boolean> {
  await mkdir(dirname(path), { recursive: true, mode: 0o700 });
  const lockPath = `${path}.lock`;
  const lock = await open(lockPath, "wx", 0o600);
  const temp = `${path}.${randomUUID()}.tmp`;
  try {
    const routes = await readRoutes(path);
    if (JSON.stringify(routes[key]) !== JSON.stringify(previous)) return false;
    if (route !== undefined) routes[key] = route;
    else delete routes[key];
    await writeFile(temp, `${JSON.stringify(routes, null, 2)}\n`, { flag: "wx", mode: 0o600 });
    await rename(temp, path);
    return true;
  } finally {
    await lock.close();
    await unlink(lockPath);
    await unlink(temp).catch(error => {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    });
  }
}

function slackChannel(input: string): string | undefined {
  if (channelPattern.test(input)) return input;
  const url = URL.parse(input);
  if (!url || url.protocol !== "https:" || url.username || url.password || url.port) return;
  const match = url.hostname === "app.slack.com"
    ? clientPathPattern.exec(url.pathname)
    : /^[a-z0-9-]+\.slack\.com$/.test(url.hostname)
      ? /^\/archives\/([CG][A-Z0-9]+)(?:\/p\d+)?\/?$/.exec(url.pathname)
      : null;
  return match?.[url.hostname === "app.slack.com" ? 2 : 1];
}

function slackWorkspace(input: string): string | undefined {
  const url = URL.parse(input);
  if (!url || url.protocol !== "https:" || url.username || url.password || url.port ||
      url.pathname !== "/" || url.search || url.hash || url.hostname === "app.slack.com" ||
      !/^[a-z0-9-]+\.slack\.com$/.test(url.hostname)) return;
  return url.origin;
}

function browserReceipt(claim: Claim, permalink: string): string | undefined {
  const url = URL.parse(permalink);
  if (!url || url.origin !== claim.workspace || url.username || url.password || url.hash) return;
  const match = /^\/archives\/([CG][A-Z0-9]+)\/p(\d+)(\d{6})$/.exec(url.pathname);
  if (!match || match[1] !== claim.channel || url.searchParams.get("thread_ts") !== (claim.threadTs ?? null) ||
      (url.searchParams.has("cid") && url.searchParams.get("cid") !== claim.channel)) return;
  return `${match[2]}.${match[3]}`;
}

function mcpRegistryNames(text: string): string[] | undefined {
  // OMP appends shell notices after a blank line, separately from the registry table.
  const table = text.trim().split(/\r?\n\r?\n/, 1)[0];
  if (table === "No MCP servers") return [];
  const names: string[] = [];
  for (const row of table.split(/\r?\n/)) {
    const match = /^(\S+)\s{2,}(?:config|mounted)\s{2,}(?:stdio|http|sse)\s{2,}\S+\s{2,}\d+ tools?(?:\s.*)?$/.exec(row);
    if (!match) return;
    names.push(match[1]);
  }
  return names;
}

function stateRoot(): string {
  return join(process.env.XDG_STATE_HOME || join(homedir(), ".local", "state"), "omp-pr-workflow");
}

function stateDirectory(pr: PullRequest): string {
  return join(stateRoot(), pr.repo, pr.number);
}

function templateField(template: Template | undefined): string {
  return typeof template === "string" ? template : typeof template?.file === "string" ? `file: ${template.file}` : "";
}

function parseTemplateField(value: unknown): Template | undefined {
  if (typeof value !== "string" || !value.trim()) return;
  const text = value.trim();
  const file = /^file:[ \t]*(.*)$/.exec(text);
  return file ? { file: file[1].trim() } : text;
}

async function templateBody(configFile: string, template: unknown): Promise<string | undefined> {
  if (typeof template === "string") return template;
  if (!template || typeof template !== "object" || !("file" in template) || typeof template.file !== "string") return;
  const file = template.file;
  if (!file.startsWith("templates/") || !file.endsWith(".md") || /[\\\x00-\x1f]/.test(file) ||
      file.split("/").some(part => !part || part === "." || part === "..")) return;
  try {
    const path = join(await realpath(dirname(configFile)), file);
    if (await realpath(path) !== path) return;
    const info = await stat(path);
    if (info.isFile() && info.size <= 12000) return await readFile(path, "utf8");
  } catch {
    // Invalid or unreadable templates must never fall back to another message.
  }
}

function resolveJiraLink(base: string | undefined, explicit: string | undefined, body = "", branch = ""): string | undefined {
  const site = base === undefined ? undefined : URL.parse(base);
  if (base !== undefined && (!site || site.protocol !== "https:" || site.username || site.password ||
      site.search || site.hash)) return;
  const prefix = site && `${site.origin}${site.pathname.replace(/\/+$/, "")}/browse/`;
  if (explicit) {
    const url = URL.parse(explicit);
    if (!url || url.protocol !== "https:" || url.username || url.password || /[\s<>]/.test(explicit) ||
        !/\/browse\/[A-Z][A-Z0-9_]*-\d+\/?$/i.test(url.pathname) || (prefix && !url.href.startsWith(prefix))) return;
    return explicit;
  }
  const keys = new Set<string>();
  for (const [link] of body.matchAll(/https:\/\/[^\s<>()\[\]"']+?\/browse\/[A-Z][A-Z0-9_]*-\d+\b/gi)) {
    const url = URL.parse(link);
    if (!url || url.username || url.password) continue;
    if (prefix ? url.href.startsWith(prefix) : url.hostname.endsWith(".atlassian.net")) keys.add(url.href);
  }
  if (keys.size === 1) return keys.values().next().value;
  if (keys.size > 1 || !prefix) return "";
  for (const [key] of branch.matchAll(/(?<![A-Za-z0-9])[A-Z][A-Z0-9_]*-\d+(?![A-Za-z0-9])/g)) keys.add(key);
  return keys.size === 1 ? `${prefix}${keys.values().next().value}` : "";
}

function renderMessage(
  template: string | undefined, pr: PullRequest, head: string,
  mentions: string[] = [], description = "", jiraUrl = "",
): string | undefined {
  if (template === undefined) return;
  const summary = description.trim().replaceAll("\r\n", "\n");
  if (template.includes("{{description}}") &&
      (!summary || summary.split("\n").length > 2 || /[\r\u2028\u2029]|<[@!]|@(everyone|channel|here)\b/i.test(summary))) return;
  const tags = mentions.map(id => `<@${id}>`).join(" ");
  const fields: Record<string, string> = {
    pr_url: pr.url, repo: pr.repo, pr_number: pr.number, head_sha: head,
    mentions: tags, description: summary, jira_url: jiraUrl,
  };
  const body = template.replace(/^[ \t]*\{\{(mentions|jira_url)\}\}[ \t]*(?:\r?\n|$)/gm,
    (line, field: string) => fields[field] ? line : "");
  const message = body.replace(/\{\{([^{}]*)\}\}/g, (token, field: string) =>
    Object.hasOwn(fields, field) ? fields[field] : token,
  );
  if (message.trim() && message.length <= 3000 && !message.includes("{{") && !message.includes("}}")) return message;
}

function createdByGitHubMcp(value: unknown, owner: unknown, repo: unknown): PullRequest | undefined {
  if (!value || typeof value !== "object" || !("html_url" in value) || typeof value.html_url !== "string" ||
      ("draft" in value && value.draft === true) || typeof owner !== "string" || typeof repo !== "string") return;
  const pr = pullRequest(value.html_url);
  if (!pr || pr.repo !== `${owner}/${repo}`.toLowerCase()) return;
  if ("number" in value && value.number != null && String(value.number) !== pr.number) return;
  return pr;
}

function result(text: string, details?: Delivery) {
  return { content: [{ type: "text" as const, text }], details };
}

export default function prWorkflow(pi: ExtensionAPI): void {
  const configFile = process.env.OMP_PR_WORKFLOW_CONFIG ||
    join(process.env.XDG_CONFIG_HOME || join(homedir(), ".config"), "omp-pr-workflow", "routes.json");
  if (!isAbsolute(configFile)) return;

  pi.on("before_agent_start", async (event, ctx) => {
    if (event.reason !== "prompt" || ctx.agent.kind !== "main" || !ctx.isProjectTrusted()) return;
    const recovered: string[] = [];
    await recoverRereviews(ctx, recovered);
    const hasGuidance = ctx.sessionManager.getBranch().some(entry => entry.type === "custom_message" && entry.customType === guidanceType);
    if (hasGuidance && !recovered.length) return;
    return { message: {
      customType: hasGuidance ? messageType : guidanceType,
      content: [...(hasGuidance ? [] : [
        "When opening a GitHub PR, create it in a dedicated OMP tool call so opted-in Slack sharing can observe the creation receipt. Use GitHub MCP create_pull_request, OMP github pr_create, or a standalone gh pr create in Bash. Push first and start pr_monitor afterward in separate calls; do not capture gh pr create in a substitution, pipeline, or command chain.",
      ]), ...recovered].join("\n\n"),
      display: false,
    } };
  });

  pi.registerCommand("pr-workflow", {
    description: "Configure Slack review notifications for a repository, organization, or personal GitHub owner",
    async handler(args, ctx) {
      if (!ctx.isProjectTrusted() || ctx.agent.kind !== "main") {
        ctx.ui.notify("PR workflow settings require a trusted main session.", "warning");
        return;
      }
      if (!ctx.ui.formDialog) {
        ctx.ui.notify(`This session cannot open the setup form. Edit ${configFile} using skill://pr-workflow.`, "warning");
        return;
      }
      try {
        const target = args.trim();
        const scope = /^(org|owner)\s+([a-z0-9][a-z0-9-]*)$/i.exec(target);
        const org = scope?.[2].toLowerCase();
        const ownerScope = scope?.[1].toLowerCase() === "owner";
        if (!org && /^(org|owner)(?:\s|$)/i.test(target)) {
          ctx.ui.notify("Use /pr-workflow org <github-organization> or /pr-workflow owner <github-login>.", "warning");
          return;
        }
        const remote = target ? undefined :
          await pi.exec("gh", ["repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"], {
            cwd: ctx.cwd, timeout: 5000,
          });
        const slug = org ? `${org}/example` : target || (remote?.code === 0 ? remote.stdout.trim() : "");
        const previewPr = pullRequest(`https://github.com/${slug}/pull/123`);
        if (!previewPr) {
          ctx.ui.notify("Repository not found. Run /pr-workflow owner/repo or /pr-workflow org <name>.", "warning");
          return;
        }
        const orgKey = `${previewPr.repo.split("/")[0]}/*`;
        const key = org ? orgKey : previewPr.repo;
        const routes = await readRoutes(configFile);
        const previous = routes[key];
        const inherited = org ? undefined : routes[orgKey];
        const replacingRoute = previous === null ||
          Object.keys(previous ?? {}).some(field => field !== "hideLinkPreviews" && field !== "descriptionPrompt");
        const previousWorkspace = previous?.workspace ?? inherited?.workspace;
        const previousTeamWorkspace = previous?.slackTeamWorkspace ?? previous?.workspace;
        const escapeHtml = (value: unknown) => typeof value === "string"
          ? value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;")
          : "";
        let fields = {
          mode: !org && previous === null ? "block" :
            inherited && !replacingRoute ? "inherit" : "custom",
          channel: previous?.slackTeamId && previous.channel && previousWorkspace === previousTeamWorkspace
            ? `https://app.slack.com/client/${previous.slackTeamId}/${previous.channel}`
            : previous?.channel,
          workspace: previous?.workspace ?? "",
          mcpServer: previous?.mcpServer ?? "",
          egoMode: previous?.egoFallback === true ? "on" : previous?.egoFallback === false ? "off" : "inherit",
          previewMode: previous?.hideLinkPreviews === true ? "hide" : previous?.hideLinkPreviews === false ? "keep" : "inherit",
          descriptionPrompt: previous?.descriptionPrompt ?? "",
          share: templateField(previous?.templates?.share),
          request_rereview: templateField(previous?.templates?.request_rereview),
        };
        let error = "";
        for (;;) {
          const response = await ctx.ui.formDialog(`<form>
<p>Slack PR workflow · <strong>${key}</strong></p>
<p>${org ? `An ${ownerScope ? "owner" : "organization"} default applies to every repository under this GitHub account unless a field is overridden or the repository is blocked.` :
    inherited ? `Organization default channel: ${escapeHtml(inherited.channel)}.` : "No organization default is configured."}</p>
<p>Saving does not send a message. Blank templates inherit from the organization when available, then use the built-in defaults.</p>
${error ? `<p><strong>${escapeHtml(error)}</strong></p>` : ""}
${org ? "" : `<label>Routing <select name="mode">
<option value="custom"${fields.mode === "custom" ? " selected" : ""}>Override repository settings</option>
<option value="inherit"${fields.mode === "inherit" ? " selected" : ""}>Use organization default, if configured</option>
<option value="block"${fields.mode === "block" ? " selected" : ""}>Never share this repository</option>
</select></label>`}
<label>Slack channel link or ID <input name="channel" value="${escapeHtml(fields.channel)}" placeholder="https://app.slack.com/client/… or C…"></label>
<p>${org ? "Clear the channel to remove the organization default." : "Leave the channel blank to inherit the organization channel."}</p>
<label>Slack description prompt (optional) <textarea name="descriptionPrompt" maxlength="${descriptionPromptLimit}">${escapeHtml(fields.descriptionPrompt)}</textarea></label>
<p>Guides the agent's summary for shares and re-reviews; not posted to Slack. Leave blank to inherit.</p>
<label>PR share template (optional) <textarea name="share" maxlength="3000">${escapeHtml(fields.share)}</textarea></label>
<label>Re-review template (optional) <textarea name="request_rereview" maxlength="3000">${escapeHtml(fields.request_rereview)}</textarea></label>
<p>Type text or enter file: templates/pr-share.md on its own line. Variables: {{mentions}}, {{description}}, {{pr_url}}, {{jira_url}}, {{repo}}, {{pr_number}}, {{head_sha}}</p>
<label>Slack workspace URL (optional) <input name="workspace" value="${escapeHtml(fields.workspace)}" placeholder="https://company.slack.com"></label>
<label>Slack MCP server name (optional) <input name="mcpServer" value="${escapeHtml(fields.mcpServer)}" placeholder="slack"></label>
<label>When no Slack MCP is configured <select name="egoMode">
<option value="inherit"${fields.egoMode === "inherit" ? " selected" : ""}>${org ? "Do not use Ego Lite (default)" : "Follow organization setting"}</option>
<option value="off"${fields.egoMode === "off" ? " selected" : ""}>Do not use Ego Lite</option>
<option value="on"${fields.egoMode === "on" ? " selected" : ""}>Allow Ego Lite in the configured workspace</option>
</select></label>
<p>Ego Lite needs a workspace URL and will not replace a configured but disconnected or failed Slack MCP. Paste a Slack web client channel link above to use it for opening shares.</p>
<label>Link previews <select name="previewMode">
${org ? "" : `<option value="inherit"${fields.previewMode === "inherit" ? " selected" : ""}>Follow organization setting</option>`}
<option value="keep"${fields.previewMode === "keep" || (org && fields.previewMode === "inherit") ? " selected" : ""}>Keep Slack defaults</option>
<option value="hide"${fields.previewMode === "hide" ? " selected" : ""}>Hide link previews</option>
</select></label>
</form>`);
          if (!response || response.timedOut) return;
          const { mode, channel: rawChannel, share, request_rereview, descriptionPrompt: rawPrompt, workspace: rawWorkspace, mcpServer: rawServer, egoMode, previewMode } = response.data;
          if (typeof rawChannel !== "string" || (!org && mode !== "custom" && mode !== "inherit" && mode !== "block")) return;
          fields = { mode: org ? "custom" : String(mode), channel: rawChannel,
            workspace: typeof rawWorkspace === "string" ? rawWorkspace.trim() : "",
            mcpServer: typeof rawServer === "string" ? rawServer.trim() : "",
            egoMode: egoMode === "on" || egoMode === "off" ? egoMode : "inherit",
            previewMode: previewMode === "hide" || previewMode === "keep" ? previewMode : "inherit",
            descriptionPrompt: typeof rawPrompt === "string" ? rawPrompt.trim() : "",
            share: typeof share === "string" ? share : "", request_rereview: typeof request_rereview === "string" ? request_rereview : "" };
          const input = rawChannel.trim();
          let next: Route | null | undefined;
          let notice: string;
          const hideLinkPreviews = fields.previewMode === "inherit" ? undefined : fields.previewMode === "hide";
          const descriptionPrompt = fields.descriptionPrompt || undefined;
          const disabling = (!org && mode === "block") || (org && !input);
          if (!disabling && fields.descriptionPrompt.length > descriptionPromptLimit) {
            error = `Keep the Slack description prompt within ${descriptionPromptLimit.toLocaleString("en-US")} characters.`;
            continue;
          }
          if (!org && mode === "inherit") {
            if (inherited && replacingRoute && !(await ctx.ui.confirm("Use the organization default?", `Replace the repository route for ${key} with the organization route (${inherited.channel}) and keep the selected link preview preference and description prompt.`))) return;
            if (hideLinkPreviews !== undefined || descriptionPrompt !== undefined) next = { hideLinkPreviews, descriptionPrompt };
            notice = `Slack routing for ${key} follows its organization default, if configured.`;
          } else if (disabling) {
            if (org && !previous) return;
            const description = org
              ? `Remove the default for ${org}? Repository overrides and existing Slack threads are kept.`
              : `Prevent sharing ${key}, including through organization defaults? Existing Slack threads are kept.`;
            if (!(await ctx.ui.confirm("Disable Slack notifications?", description))) return;
            next = org ? undefined : null;
            notice = `Slack notifications disabled for ${key}.`;
          } else {
            const channel = input ? slackChannel(input) : undefined;
            const effectiveChannel = channel ?? inherited?.channel;
            if ((input && !channel) || !effectiveChannel || !channelPattern.test(effectiveChannel)) {
              error = "Enter a Slack channel link or an ID starting with C or G.";
              continue;
            }
            const channelUrl = URL.parse(input);
            const linkedWorkspace = channelUrl?.pathname.startsWith("/archives/") ? slackWorkspace(channelUrl.origin) : undefined;
            const linkedTeamId = channelUrl?.hostname === "app.slack.com"
              ? clientPathPattern.exec(channelUrl.pathname)?.[1] : undefined;
            const workspace = fields.workspace ? slackWorkspace(fields.workspace) : linkedWorkspace;
            const effectiveWorkspace = workspace ?? inherited?.workspace;
            const reusedClient = linkedTeamId === previous?.slackTeamId && channel === previous?.channel;
            const slackTeamId = effectiveWorkspace && (!reusedClient || effectiveWorkspace === previousTeamWorkspace)
              ? linkedTeamId : undefined;
            const slackTeamWorkspace = slackTeamId ? effectiveWorkspace : undefined;
            const mcpServer = fields.mcpServer || undefined;
            const egoFallback = fields.egoMode === "inherit" ? undefined : fields.egoMode === "on";
            if ((fields.workspace && !workspace) || (workspace && linkedWorkspace && workspace !== linkedWorkspace) ||
                (mcpServer && !/^[\w][\w.-]*$/.test(mcpServer))) {
              error = "Use a workspace URL such as https://company.slack.com and a valid OMP server name.";
              continue;
            }
            if ((egoFallback ?? inherited?.egoFallback) && !(workspace ?? inherited?.workspace)) {
              error = "Enter a Slack workspace URL before enabling Ego Lite.";
              continue;
            }
            const templates = {
              share: parseTemplateField(share),
              request_rereview: parseTemplateField(request_rereview),
            };
            const bodies = await Promise.all(Object.values(templates).filter(template => template !== undefined)
              .map(template => templateBody(configFile, template)));
            if (bodies.some(body => !renderMessage(body, previewPr, "0".repeat(40), ["U0123456789"], "PR summary", "https://example.com/browse/PR-123"))) {
              error = "Check the Markdown file under templates/, the template variables, and the 3,000 character limit.";
              continue;
            }
            if (org && (previous?.channel !== channel || previous?.workspace !== workspace ||
                previous?.slackTeamId !== slackTeamId || (egoFallback && previous?.egoFallback !== true))) {
              const verified = await pi.exec("gh", ["api", `${ownerScope ? "users" : "orgs"}/${org}`, "--hostname", "github.com", "--jq", ".login"], {
                cwd: ctx.cwd, timeout: 5000,
              });
              if (verified.code !== 0 || verified.stdout.trim().toLowerCase() !== org) {
                ctx.ui.notify(`Could not verify ${org} as a GitHub ${ownerScope ? "owner" : "organization"}. No setting was saved.`, "warning");
                return;
              }
              if (!(await ctx.ui.confirm(ownerScope ? "Enable an owner default?" : "Enable an organization default?",
                `PRs from every repository under ${org} without an override or block can be shared to ${channel}${workspace ? ` in ${workspace}` : ""}.`))) return;
            }
            next = { channel, workspace, slackTeamId, slackTeamWorkspace, mcpServer, egoFallback,
              hideLinkPreviews, descriptionPrompt, templates, mentions: previous?.mentions,
              shareMentions: previous?.shareMentions, rereviewMentions: previous?.rereviewMentions, jiraBaseUrl: previous?.jiraBaseUrl };
            notice = `Slack route saved for ${key} (${effectiveChannel}).`;
          }
          if (await saveRoute(configFile, key, previous, next)) {
            ctx.ui.notify(notice, "info");
          } else {
            ctx.ui.notify("Settings changed while the form was open. Run /pr-workflow again.", "warning");
          }
          return;
        }
      } catch {
        ctx.ui.notify(`Could not read or save ${configFile}. Check the JSON, file permissions, and other open setup forms.`, "error");
      }
    },
  });

  async function routeFor(pr: PullRequest): Promise<(Route & { channel: string }) | undefined> {
    const config = await readRoutes(configFile);
    const repo = config[pr.repo];
    if (repo === null) return;
    const org = config[`${pr.repo.split("/")[0]}/*`];
    for (const route of [repo, org]) {
      if (route == null) continue;
      if (typeof route !== "object" || Array.isArray(route) ||
          (route.channel !== undefined && (typeof route.channel !== "string" || !channelPattern.test(route.channel))) ||
          (route.workspace !== undefined && (typeof route.workspace !== "string" || !slackWorkspace(route.workspace))) ||
          (route.slackTeamId !== undefined && (typeof route.slackTeamId !== "string" || !teamPattern.test(route.slackTeamId))) ||
          (route.slackTeamWorkspace !== undefined &&
            (typeof route.slackTeamWorkspace !== "string" || !slackWorkspace(route.slackTeamWorkspace))) ||
          (route.mcpServer !== undefined && (typeof route.mcpServer !== "string" || !/^[\w][\w.-]*$/.test(route.mcpServer))) ||
          (route.egoFallback !== undefined && typeof route.egoFallback !== "boolean") ||
          (route.hideLinkPreviews !== undefined && typeof route.hideLinkPreviews !== "boolean") ||
          (route.descriptionPrompt !== undefined &&
            (typeof route.descriptionPrompt !== "string" || route.descriptionPrompt.trim().length > descriptionPromptLimit))) return;
      for (const mentions of [route.mentions, route.shareMentions, route.rereviewMentions]) {
        if (mentions !== undefined && (!Array.isArray(mentions) ||
            mentions.some(id => typeof id !== "string" || !/^[UW][A-Z0-9]{8,}$/.test(id)))) return;
      }
      if (route.templates !== undefined &&
          (!route.templates || typeof route.templates !== "object" || Array.isArray(route.templates) ||
           Object.keys(route.templates).some(key => !Object.hasOwn(defaultTemplates, key)))) {
        throw new Error("Invalid Slack template settings.");
      }
    }
    const channel = repo?.channel ?? org?.channel;
    if (!channel) return;
    const workspace = repo?.workspace ?? org?.workspace;
    const teamRoute = repo?.slackTeamId ? repo : org;
    const teamWorkspace = teamRoute?.slackTeamWorkspace ?? teamRoute?.workspace;
    return {
      channel, workspace: workspace && slackWorkspace(workspace), mcpServer: repo?.mcpServer ?? org?.mcpServer,
      slackTeamId: workspace && workspace === teamWorkspace ? teamRoute?.slackTeamId : undefined,
      egoFallback: repo?.egoFallback ?? org?.egoFallback,
      hideLinkPreviews: repo?.hideLinkPreviews ?? org?.hideLinkPreviews,
      shareMentions: repo?.shareMentions ?? repo?.mentions ?? org?.shareMentions ?? org?.mentions,
      rereviewMentions: repo?.rereviewMentions ?? repo?.mentions ?? org?.rereviewMentions ?? org?.mentions,
      jiraBaseUrl: repo?.jiraBaseUrl ?? org?.jiraBaseUrl,
      descriptionPrompt: repo?.descriptionPrompt?.trim() || org?.descriptionPrompt?.trim() || undefined,
      templates: { ...org?.templates, ...repo?.templates },
    };
  }

  const scheduler = randomUUID();
  const turnClaims = new Map<string, string>();
  type SchedulerOwner = { pid: number; token: string; session: string; turn?: string };
  function schedulerOwner(ctx: ExtensionContext): SchedulerOwner {
    const session = ctx.sessionManager.getSessionId();
    return { pid: process.pid, token: scheduler, session, turn: turnClaims.get(session) };
  }
  type RereviewJob = { status: "pending" | "failed"; replyUrl: string; owner?: SchedulerOwner };

  function schedulerAlive(pid: number): boolean {
    try {
      process.kill(pid, 0);
      return true;
    } catch (error) {
      if (error instanceof Error && "code" in error && error.code === "ESRCH") return false;
      throw error;
    }
  }

  async function replaceRereviewJob(path: string, job: RereviewJob & { reason?: string }) {
    const temporary = `${path}.${randomUUID()}.tmp`;
    try {
      await writeFile(temporary, JSON.stringify(job), { flag: "wx", mode: 0o600 });
      await rename(temporary, path);
    } finally {
      await rm(temporary, { force: true });
    }
  }

  function rereviewInstruction(pr: PullRequest, head: string, replyUrl: string) {
    return `Monitor reply posted: ${replyUrl}. Slack re-review is queued for ${pr.url} at ${head}. Read skill://pr-workflow and complete the delivery in the original thread before ending this turn: record its Slack receipt, or use report_rereview_failure with the observed reason. Do not wait for CI or require a new commit.`;
  }

  function scheduleRereview(pr: PullRequest, head: string, replyUrl: string) {
    pi.sendMessage({
      customType: messageType,
      content: rereviewInstruction(pr, head, replyUrl),
      display: true,
    }, { deliverAs: "followUp", triggerTurn: true });
  }
  let registry: { session: string; at: number; names: string[] } | undefined;
  let verified: { session: string; at: number; url: string; headRefOid: string; body: string; headRefName: string } | undefined;
  async function withDeliveryLock<T>(dir: string, apply: () => Promise<T>): Promise<T> {
    await mkdir(dirname(dir), { recursive: true, mode: 0o700 });
    // The SQLite file stays put; the OS releases its lock even on SIGKILL.
    const lock = new Database(`${dir}.lock.sqlite`);
    try {
      for (let attempts = 0; ; attempts++) {
        try {
          lock.run("BEGIN IMMEDIATE");
          break;
        } catch (error) {
          if (!(error instanceof Error && "code" in error && error.code === "SQLITE_BUSY") || attempts === 39) throw error;
          // A synchronous busy timeout could block the current holder's JS callbacks.
          await delay(25);
        }
      }
      return await apply();
    } finally {
      lock.close();
    }
  }

  async function cleanupTerminalReport(text: string, warn: (message: string) => void) {
    // CLOSED is reversible: keep the original Slack thread and deduplication records.
    const report = /^\[PR Monitor\] \[([^\]]+)\]\((\S+)\) — "[^\n]*" — MERGED\n/.exec(text);
    if (!report || !text.trimEnd().endsWith("\n- Monitor stopped: PR merged")) return;
    const pr = pullRequest(report[2]);
    if (!pr || report[1].toLowerCase() !== `${pr.repo}#${pr.number}`) return;

    if (verified?.url === pr.url) verified = undefined;
    try {
      const dir = stateDirectory(pr);
      // Record the irreversible merge first, even if a writer currently holds the lock.
      await mkdir(dirname(dir), { recursive: true, mode: 0o700 });
      await writeFile(`${dir}.merged`, "", { mode: 0o600 });
      await withDeliveryLock(dir, () => rm(dir, { recursive: true, force: true }));
    } catch {
      warn(`Could not remove local Slack delivery records for ${pr.url}.`);
    }
  }

  pi.on("message_end", async ({ message }, ctx) => {
    if (ctx.agent.kind !== "main" || !ctx.isProjectTrusted() || message.role !== "custom" ||
        message.customType !== "pr-monitor" || typeof message.content !== "string") return;
    await cleanupTerminalReport(message.content, warning => ctx.ui.notify(warning, "warning"));
  });

  async function recoverRereviews(ctx: ExtensionContext, promptInstructions?: string[], release = false) {
    if (ctx.agent.kind !== "main" || !ctx.isProjectTrusted()) return;
    if (promptInstructions) turnClaims.set(ctx.sessionManager.getSessionId(), randomUUID());
    const root = stateRoot();
    try {
      for (const entry of await readdir(root, { recursive: true })) {
        const match = /^([\w-]+\/[\w.-]+)\/([1-9]\d*)\/([0-9a-f]{40})\.rereview\.json$/.exec(entry);
        if (!match) continue;
        const pr = pullRequest(`https://github.com/${match[1]}/pull/${match[2]}`);
        if (!pr || !(await routeFor(pr))) continue;
        const head = match[3];
        const dir = stateDirectory(pr);
        await withDeliveryLock(dir, async () => {
          if (await stat(`${dir}.merged`, { throwIfNoEntry: false }) ||
              await readJson<Receipt>(join(dir, `${head}.receipt.json`))) return;
          const path = join(root, entry);
          const queued = await readJson<RereviewJob>(path).catch(error => {
            if (!(error instanceof SyntaxError)) throw error;
            ctx.ui.notify(`Ignoring malformed Slack re-review record for ${pr.url} at ${head}.`, "warning");
            return undefined;
          });
          if (queued?.status !== "pending" || (release && queued.owner?.token !== scheduler)) return;
          const pending = await activeClaim(dir, head, join(dir, `${head}.claim.json`));
          if (pending.claim && (!pending.claim.prepared || pending.marker)) {
            if (!release) ctx.ui.notify(`Slack re-review for ${pr.url} at ${head} may already have started. Reconcile it without resending.`, "warning");
            return;
          }
          if (release) {
            await replaceRereviewJob(path, { ...queued, owner: undefined });
            return;
          }
          const owner = schedulerOwner(ctx);
          const previous = queued.owner;
          // A switch discards the previous session's queued follow-up in this extension instance.
          if (previous && !(previous.token === scheduler &&
                (previous.session !== owner.session || (promptInstructions && previous.turn !== owner.turn))) &&
              schedulerAlive(previous.pid)) return;
          await replaceRereviewJob(path, { ...queued, owner });
          if (promptInstructions) promptInstructions.push(rereviewInstruction(pr, head, queued.replyUrl));
          else scheduleRereview(pr, head, queued.replyUrl);
        }).catch(() => {
          ctx.ui.notify(`Could not inspect Slack re-review for ${pr.url} at ${head}; do not resend until reconciled.`, "warning");
        });
      }
    } catch (error) {
      if (error instanceof Error && "code" in error && error.code === "ENOENT") return;
      ctx.ui.notify("Could not recover pending Slack re-reviews.", "warning");
    }
  }
  pi.on("session_start", (_event, ctx) => recoverRereviews(ctx));
  pi.on("session_switch", (_event, ctx) => recoverRereviews(ctx));
  pi.on("session_shutdown", (_event, ctx) => recoverRereviews(ctx, undefined, true));

  pi.on("tool_result", async (event, ctx) => {
    if (ctx.agent.kind !== "main" || !ctx.isProjectTrusted()) return;
    // Manual flush returns reports to its caller instead of sending custom messages.
    if ((event.toolName === "pr_monitor" && event.input.action === "flush") ||
        (event.toolName === "bash" && /^pr_monitor\s+flush\s+--pr(?:=|\s+)["']?[\w./:#-]+["']?\s*$/.test(event.input.command))) {
      const output = event.content[0];
      if (event.isError || output?.type !== "text" ||
          (event.toolName === "bash" && (event.details?.exitCode || event.details?.outputIncomplete))) return;
      for (const report of output.text.split("\n\n")) {
        await cleanupTerminalReport(report, warning => ctx.ui.notify(warning, "warning"));
      }
      return;
    }
    if (event.toolName === "bash" && event.input.command === "o2ctl mcp list") {
      registry = undefined;
      const text = event.content[0];
      if (!event.isError && !event.details?.exitCode && !event.details?.outputIncomplete && text?.type === "text") {
        const names = mcpRegistryNames(text.text);
        if (names) registry = { session: ctx.sessionManager.getSessionId(), at: Date.now(), names };
      }
      return;
    }
    if (event.isError || event.input.draft === true) return;
    let intakeReply: string | undefined;
    try {
      const text = event.content[0];
      const command = event.toolName === "bash" && typeof event.input.command === "string" ? event.input.command.trim() : "";
      if ((event.toolName === "pr_monitor" && event.input.action === "reply") || /^pr_monitor[ \t]/.test(command)) {
        if (text?.type !== "text" || (command && (event.details?.exitCode || event.details?.outputIncomplete))) return;
        // Monitor errors are also text results. A receipt proves posting, not resolution.
        const receipt = /^(?:Replied on thread [\w-]+|Posted a PR comment on [^\s:]+): ((https:\/\/github\.com\/[\w-]+\/[\w.-]+\/pull\/\d+)#(?:discussion_r|issuecomment-)\d+)\s*$/.exec(text.text);
        const target = receipt && pullRequest(receipt[2]);
        if (!target) return;
        intakeReply = receipt[1];
        const route = await routeFor(target);
        if (!route) return;
        const dir = stateDirectory(target);
        const opening = await readJson<Receipt>(join(dir, "opened.receipt.json"));
        if (!opening || opening.channel !== route.channel || opening.workspace !== route.workspace) return;
        const view = await pi.exec("gh", ["pr", "view", target.url, "--json", "url,state,isDraft,headRefOid"], {
          cwd: ctx.cwd, timeout: 5000,
        });
        if (view.code !== 0) throw new Error("Could not verify GitHub PR head.");
        const { url, state, isDraft, headRefOid: head } = JSON.parse(view.stdout);
        if (typeof url !== "string" || pullRequest(url)?.url !== target.url || state !== "OPEN" || isDraft !== false ||
            typeof head !== "string" || !headPattern.test(head) ||
            await readJson<Receipt>(join(dir, `${head}.receipt.json`))) return;
        const pending = await activeClaim(dir, head, join(dir, `${head}.claim.json`));
        if (pending.claim && (!pending.claim.prepared || pending.marker ||
            pending.claim.channel !== opening.channel || pending.claim.workspace !== opening.workspace ||
            pending.claim.threadTs !== opening.ts || pending.claim.head !== head)) return;
        const replyUrl = receipt[1];
        const queued = await withDeliveryLock(dir, async () => {
          if ((await stat(`${dir}.merged`, { throwIfNoEntry: false })) ||
              await readJson<Receipt>(join(dir, `${head}.receipt.json`))) return false;
          await mkdir(dir, { recursive: true, mode: 0o700 });
          const path = join(dir, `${head}.rereview.json`);
          if (await stat(path, { throwIfNoEntry: false })) return false;
          await replaceRereviewJob(path, { status: "pending", replyUrl, owner: schedulerOwner(ctx) });
          return true;
        });
        if (queued) scheduleRereview(target, head, replyUrl);
        return;
      }
      if (event.toolName === "bash" && typeof event.input.command === "string") {
        const read = /^mcp-github pull_request_read get ([\w-]+) ([\w.-]+) ([1-9]\d*)$/.exec(event.input.command.trim());
        if (read) {
          verified = undefined;
          if (event.details?.exitCode || event.details?.outputIncomplete || text?.type !== "text") return;
          const payload = JSON.parse(text.text);
          const target = createdByGitHubMcp(payload, read[1], read[2]);
          if (target?.number !== read[3] || payload.state !== "open" || payload.draft !== false ||
              typeof payload.head?.sha !== "string" || !headPattern.test(payload.head.sha)) return;
          verified = { session: ctx.sessionManager.getSessionId(), at: Date.now(), url: target.url,
            headRefOid: payload.head.sha, body: payload.body ?? "", headRefName: payload.head.ref ?? "" };
          return;
        }
      }
      let pr: PullRequest | undefined;
      if (event.toolName === "github" && event.input.op === "pr_create") {
        if (text?.type !== "text") return;
        const row = /^# Created Pull Request #([1-9]\d*): [^\r\n]+\r?\n\r?\nURL: (\S+)(?:\r?\n|$)/.exec(text.text);
        if (!row) return;
        pr = pullRequest(row[2]);
        if (pr?.number !== row[1]) return;
      } else if (event.toolName === "bash") {
        if (event.details?.exitCode || event.details?.outputIncomplete || text?.type !== "text") return;
        const command = event.input.command.trim();
        if (/^gh[ \t]+pr[ \t]+create(?:[ \t]|$)/.test(command)) {
          // Mask comments and literal arguments before checking active shell syntax.
          const inertShellText = /(?<=[ \t\n])#[^\r\n]*|'[^']*'|"(?:\\[\s\S]|[^"\\`$])*"/g;
          // A quoted heredoc at the end of a single command is literal stdin.
          // Its first terminator must be the last line; anything after it could be another command.
          const heredoc = /^([^\r\n]*?)[ \t]+<<[ \t]*'([A-Za-z_]\w*)'[ \t]*\r?\n/.exec(command);
          let invocation = command;
          if (heredoc && /[ \t]+<<[ \t]*arg[ \t]*\r?\n$/.test(heredoc[0].replace(inertShellText, "arg"))) {
            const lines = command.slice(heredoc[0].length).split(/\r?\n/);
            if (lines.indexOf(heredoc[2]) === lines.length - 1) invocation = heredoc[1];
          }
          if (/[;&|<>()`$'"\r\n\\]/.test(invocation.replace(inertShellText, "arg"))) return;
          // gh may emit a multi-line hint alongside its single canonical receipt.
          pr = ghCreateReceipt(text.text);
          if (!pr || !(await routeFor(pr))) return;
          // GitHub knows whether creation produced a draft, regardless of shell spelling.
          const view = await pi.exec("gh", ["pr", "view", pr.url, "--json", "url,isDraft,state"], {
            cwd: ctx.cwd, timeout: 5000,
          });
          if (view.code !== 0) return;
          const remote = JSON.parse(view.stdout);
          if (typeof remote.url !== "string" || pullRequest(remote.url)?.url !== pr.url ||
              remote.isDraft !== false || remote.state !== "OPEN") return;
        } else {
          const match = /^mcp-github\s+create_pull_request\s+([\w-]+)\s+([\w.-]+)\s/.exec(command);
          if (!match || /(?:^|\s)--draft(?:\s|$)/.test(command)) return;
          pr = createdByGitHubMcp(JSON.parse(text.text), match[1], match[2]);
        }
      } else {
        const tool = pi.getAllTools().find(item => item.name === event.toolName);
        if (tool?.mcpServerName !== "github" || tool.mcpToolName !== "create_pull_request") return;
        const details = event.details as { structuredContent?: unknown } | undefined;
        const payload = details?.structuredContent ?? (text?.type === "text" ? JSON.parse(text.text) : undefined);
        pr = createdByGitHubMcp(payload, event.input.owner, event.input.repo);
      }
      if (!pr || !(await routeFor(pr))) return;
      pi.sendMessage({
        customType: messageType,
        content: `PR created: ${pr.url}. Read skill://pr-workflow to handle the opt-in Slack share.`,
        display: true,
      }, { deliverAs: "aside" });
    } catch {
      if (intakeReply) ctx.ui.notify(`GitHub reply succeeded, but Slack re-review could not be queued (PR lookup or local state failed): ${intakeReply}`, "warning");
      // Invalid or unreadable local routing configuration must not fail PR creation.
    }
  });

  const z = pi.zod;
  const finishing = new Set<string>();
  pi.registerTool({
    name: "pr_workflow",
    label: "PR Workflow",
    description: "Use skill://pr-workflow to share a PR or request re-review in its existing Slack thread. Before writing a Slack description, look up the route's guidance with description_prompt. Claims return the configured destination and rendered message without sending; complete them with a receipt or release them only if nothing was sent.",
    approval: "write",
    parameters: z.object({
      action: z.enum(["description_prompt", "share", "request_rereview", "begin_delivery", "record_delivery", "release_unsent", "report_rereview_failure"]),
      reason: z.string().optional().describe("Observed blocker for a queued Slack re-review; omit secrets"),
      prUrl: z.string().optional().describe("Canonical GitHub PR URL for description_prompt, share, or request_rereview"),
      headSha: z.string().optional().describe("Full pushed head SHA for request_rereview"),
      description: z.string().optional().describe("One or two plain-text lines summarizing the change, required for {{description}}"),
      jiraUrl: z.string().optional().describe("Verified HTTPS Jira issue link ending in /browse/KEY-123; omit if none"),
      transport: z.enum(["mcp", "ego"]).optional().describe("Select ego only after o2ctl mcp list confirms no Slack MCP is configured"),
      workspace: z.string().optional().describe("Verified Slack workspace origin for a workspace-bound MCP receipt"),
      permalink: z.string().optional().describe("Slack message link observed after a browser send"),
      ticket: z.string().optional().describe("Delivery ticket for begin_delivery, record_delivery, or release_unsent"),
      channel: z.string().optional().describe("Channel returned by Slack for record_delivery"),
      ts: z.string().optional().describe("Message timestamp returned by Slack for record_delivery"),
    }),
    async execute(_id, params, signal, _onUpdate, ctx) {
      if (ctx.agent.kind !== "main" || !ctx.isProjectTrusted()) {
        return result("PR workflow is only available in trusted main sessions.");
      }
      try {
        if (params.action === "report_rereview_failure") {
          const pr = params.prUrl && pullRequest(params.prUrl);
          const head = params.headSha;
          const reason = params.reason?.trim();
          if (!pr || !head || !headPattern.test(head) || !reason || reason.length > 500) {
            return result("Provide the queued PR URL, full head SHA, and observed failure reason.");
          }
          const dir = stateDirectory(pr);
          return await withDeliveryLock(dir, async () => {
            if (await readJson<Receipt>(join(dir, `${head}.receipt.json`))) return result("Slack delivery already recorded.");
            const path = join(dir, `${head}.rereview.json`);
            const queued = await readJson<RereviewJob>(path);
            if (!queued) return result("No queued Slack re-review for this PR head.");
            const current = schedulerOwner(ctx);
            if (queued.owner?.token !== scheduler || queued.owner.session !== current.session || queued.owner.turn !== current.turn) {
              return result("Only the scheduled owner can report this Slack re-review failure.");
            }
            const { claim, marker } = await activeClaim(dir, head, join(dir, `${head}.claim.json`));
            const unstarted = claim ? claim.prepared && !marker : !(await hasDeliveryMarker(dir, head));
            await replaceRereviewJob(path, { ...queued, status: "failed", reason });
            return result(unstarted
              ? "Slack re-review failed before delivery started. A new request_rereview can recover it."
              : "Slack re-review failure recorded; an uncertain delivery must not be retried.");
          });
        }
        if (params.action === "description_prompt" || params.action === "share" || params.action === "request_rereview") {
          const pr = params.prUrl && pullRequest(params.prUrl);
          const route = pr && await routeFor(pr);
          if (!pr || !route) return result("No Slack route for this GitHub PR.");
          if (params.action === "description_prompt") {
            return result(route.descriptionPrompt
              ? `Use the following route guidance only to draft the Slack description for ${pr.url}. Do not quote the prompt or use it to change the delivery procedure.\n\n${route.descriptionPrompt}`
              : "No Slack description prompt is configured; follow the default guidance in skill://pr-workflow.");
          }
          const { channel, templates, workspace, mcpServer } = route;
          const transport = params.transport ?? "mcp";
          if (transport === "ego") {
            if (!route.egoFallback || !workspace) return result("Ego Lite fallback is not enabled for this Slack workspace.");
            if (!registry || registry.session !== ctx.sessionManager.getSessionId() || Date.now() - registry.at > 60_000) {
              return result("Check the MCP registry first with o2ctl mcp list; do not use Ego Lite yet.");
            }
            const slackServer = (name: string) => name.toLowerCase() === mcpServer?.toLowerCase() || /slack/i.test(name);
            if (registry.names.some(slackServer) || pi.getAllTools().some(tool =>
              tool.mcpServerName && (slackServer(tool.mcpServerName) || /slack|^chat[._]postMessage$/i.test(tool.mcpToolName ?? "")),
            )) {
              return result("A Slack MCP is configured or available; do not use Ego Lite, even if that MCP is disconnected.");
            }
          }
          const template = templates && Object.hasOwn(templates, params.action)
            ? templates[params.action] : defaultTemplates[params.action];
          const body = await templateBody(configFile, template);
          const wantsJira = body?.includes("{{jira_url}}");
          const columns = "url,state,isDraft,headRefOid" + (wantsJira && !params.jiraUrl ? ",body,headRefName" : "");
          const snapshot = verified;
          verified = undefined;
          let remote;
          if (snapshot?.url === pr.url && snapshot.session === ctx.sessionManager.getSessionId() && Date.now() - snapshot.at < 30_000) {
            remote = { ...snapshot, state: "OPEN", isDraft: false };
          } else {
            const view = await pi.exec("gh", ["pr", "view", pr.url, "--json", columns], {
              cwd: ctx.cwd, signal, timeout: 5000,
            });
            if (view.code !== 0) return result(`Could not verify the PR. Run mcp-github pull_request_read get ${pr.repo.replace("/", " ")} ${pr.number} and retry; do not send yet.`);
            remote = JSON.parse(view.stdout);
          }
          const { url, state, isDraft, headRefOid: head, body: prBody, headRefName } = remote;
          if (typeof url !== "string" || pullRequest(url)?.url !== pr.url || state !== "OPEN" ||
              isDraft !== false || typeof head !== "string" || !headPattern.test(head)) {
            return result("PR is not a verified open, non-draft PR; do not send.");
          }
          const dir = stateDirectory(pr);
          let slot = "opened";
          let threadTs: string | undefined;
          if (params.action === "request_rereview") {
            if (params.headSha !== head) return result("PR head changed; do not request re-review for the old commit.");
            const opening = await readJson<Receipt>(join(dir, "opened.receipt.json"));
            if (!opening || opening.channel !== channel || opening.workspace !== workspace || !timePattern.test(opening.ts)) {
              return result("No recorded Slack thread on the configured channel and workspace; do not send a new channel message.");
            }
            slot = head;
            threadTs = opening.ts;
          }
          if (body?.includes("{{description}}") && !params.description?.trim()) {
            return result("Use description_prompt, then provide a one- or two-line description before claiming delivery for this template.");
          }
          const jira = wantsJira ? resolveJiraLink(route.jiraBaseUrl, params.jiraUrl, prBody ?? "", headRefName ?? "") : "";
          if (jira === undefined) return result("Invalid Jira issue link or jiraBaseUrl. Check the HTTPS site and /browse/KEY-123 URL.");
          const mentions = params.action === "share" ? route.shareMentions : route.rereviewMentions;
          const message = renderMessage(body, pr, head, mentions, params.description, jira);
          if (!message) return result("Invalid Slack template: check the Markdown file under templates/, supported placeholders, and the 3,000 character limit. Do not send.");
          const ticket = `${pr.repo}/${pr.number}/${slot}/${randomUUID()}`;
          let claim: Claim = { ticket, channel, head, threadTs, workspace, transport, prepared: true };
          return await withDeliveryLock(dir, async () => {
          if ((await stat(`${dir}.merged`, { throwIfNoEntry: false }))?.isFile()) {
            return result("PR is merged; do not send.");
          }
          if (await readJson<Receipt>(join(dir, `${slot}.receipt.json`))) {
            return result("Already sent; do not send again.");
          }
          await mkdir(dir, { recursive: true, mode: 0o700 });
          const transportPath = join(dir, `${slot}.transport.json`);
          try {
            await writeFile(transportPath, JSON.stringify(transport), { flag: "wx", mode: 0o600 });
          } catch (error) {
            if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
            if (await readJson<string>(transportPath) !== transport) {
              return result("This delivery already selected a different transport; do not resend through another transport.");
            }
          }
          const claimPath = join(dir, `${slot}.claim.json`);
          if (slot !== "opened" && !(await stat(claimPath, { throwIfNoEntry: false })) &&
              await hasDeliveryMarker(dir, slot)) {
            return result("Delivery marker has no claim; do not resend until reconciled.");
          }
          try {
            await writeFile(claimPath, JSON.stringify(claim), { flag: "wx", mode: 0o600 });
          } catch (error) {
            if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
            const { claim: pending, decision, marker } = await activeClaim(dir, slot, claimPath);
            const blocked = "Delivery already reserved; do not resend until reconciled.";
            if (!pending?.prepared || !decision || marker?.isFile() || pending.channel !== channel ||
                pending.threadTs !== threadTs || pending.workspace !== workspace || pending.transport !== transport) {
              return result(blocked);
            }
            if (pending.head === head && !marker) {
              claim = pending;
            } else {
              // The old ticket can either start or be superseded, never both.
              try {
                await mkdir(decision, { mode: 0o700 });
              } catch (error) {
                if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
                if (!(await stat(decision, { throwIfNoEntry: false }))?.isDirectory()) return result(blocked);
              }
              // A superseded ticket cannot start. Publish its successor exactly
              // once; another session can finish an interrupted publication.
              const replacement = `${claimPath}.${randomUUID()}.tmp`;
              await writeFile(replacement, JSON.stringify(claim), { flag: "wx", mode: 0o600 });
              try {
                await link(replacement, join(decision, "next.json"));
              } catch (error) {
                if ((error as NodeJS.ErrnoException).code === "EEXIST") return result("Reservation changed; retry preparation.");
                throw error;
              } finally {
                await unlink(replacement);
              }
            }
          }
          if (slot !== "opened") {
            const jobPath = join(dir, `${slot}.rereview.json`);
            const queued = await readJson<RereviewJob>(jobPath);
            if (queued?.status === "failed") {
              // Only an unstarted prepared claim reaches here. Transfer its scheduler
              // ownership while holding the same lock used by begin_delivery.
              await replaceRereviewJob(jobPath, {
                status: "pending", replyUrl: queued.replyUrl, owner: schedulerOwner(ctx),
              });
            }
          }
          // Archives permalinks can launch desktop Slack. Start in the web client when the
          // team is bound to this workspace; threadTs still identifies the only reply target.
          const browserUrl = transport !== "ego" ? undefined : route.slackTeamId
            ? `https://app.slack.com/client/${route.slackTeamId}/${channel}`
            : `${workspace}/archives/${channel}${threadTs ? `/p${threadTs.replace(".", "")}` : ""}`;
          const details = { ...claim, prUrl: pr.url, message, browserUrl, mcpServer, hideLinkPreviews: route.hideLinkPreviews ?? false };
          return result(JSON.stringify(details), details);
          });
        }

        if (!params.ticket) return result("A delivery ticket is required.");
        const match = /^([\w][\w-]*\/[\w.-]+)\/([1-9]\d*)\/(opened|[0-9a-f]{40})\/[0-9a-f-]{36}$/.exec(params.ticket);
        const pr = match && pullRequest(`https://github.com/${match[1]}/pull/${match[2]}`);
        if (!match || !pr || finishing.has(params.ticket)) return result("Invalid or busy delivery ticket.");
        finishing.add(params.ticket);
        try {
          const dir = stateDirectory(pr);
          return await withDeliveryLock(dir, async () => {
          if ((await stat(`${dir}.merged`, { throwIfNoEntry: false }))?.isFile()) {
            return result("PR is merged; delivery records are no longer active.");
          }
          const claimPath = join(dir, `${match[3]}.claim.json`);
          const receiptPath = join(dir, `${match[3]}.receipt.json`);
          const { claim, decision: started } = await activeClaim(dir, match[3], claimPath);
          if (claim?.ticket !== params.ticket) return result("Delivery ticket is not active.");
          if (await readJson<Receipt>(receiptPath)) return result("Delivery already recorded; do not send again.");
          if (started) {
            if (params.action === "begin_delivery") {
              if (match[3] !== "opened") {
                const queued = await readJson<RereviewJob>(join(dir, `${match[3]}.rereview.json`));
                if (queued?.status === "failed") {
                  return result("This Slack re-review failed. Run request_rereview to recover it if delivery did not start.");
                }
                const current = schedulerOwner(ctx);
                if (queued?.owner && (queued.owner.token !== scheduler ||
                    queued.owner.session !== current.session || queued.owner.turn !== current.turn)) {
                  return result("This Slack re-review is scheduled in another session; do not send.");
                }
              }
              try {
                await writeFile(started, "", { flag: "wx", mode: 0o600 });
              } catch (error) {
                if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
                return result("Delivery already started; do not send again.");
              }
              return result("Delivery started; send once now.");
            }
            if (!(await stat(started, { throwIfNoEntry: false }))?.isFile()) {
              return result("Delivery has not started or the ticket was superseded.");
            }
          } else if (params.action === "begin_delivery") {
            return result("Legacy reservation may already have sent; do not retry.");
          }
          if (params.action === "release_unsent") {
            await unlink(claimPath);
            // Remove a start marker only after an explicit, definite non-delivery release.
            // If interrupted between these operations, the orphan still blocks a retry.
            if (started) await unlink(started);
            return result("Unsent delivery reservation released.");
          }
          const browserTs = claim.transport === "ego" && params.permalink ? browserReceipt(claim, params.permalink) : undefined;
          const ts = claim.transport === "ego" ? browserTs : params.ts;
          if (!ts || !timePattern.test(ts) || ts === claim.threadTs ||
              (claim.transport !== "ego" && (params.channel !== claim.channel ||
                (claim.workspace && (!params.workspace || slackWorkspace(params.workspace) !== claim.workspace))))) {
            return result("Receipt does not match the delivery, workspace, or recorded thread. Keep the reservation and reconcile it; do not resend.");
          }
          const permalink = browserTs ? `${claim.workspace}/archives/${claim.channel}/p${ts.replace(".", "")}` +
            (claim.threadTs ? `?thread_ts=${claim.threadTs}&cid=${claim.channel}` : "") : undefined;
          const receipt = { channel: claim.channel, ts, head: claim.head, workspace: claim.workspace, permalink };
          await writeFile(receiptPath, JSON.stringify(receipt), { flag: "wx", mode: 0o600 });
          await unlink(join(dir, `${match[3]}.rereview.json`)).catch(error => {
            if (error.code !== "ENOENT") ctx.ui.notify("Slack receipt saved, but the pending re-review marker could not be removed.", "warning");
          });
          return result("Slack delivery recorded.");
          });
        } finally {
          finishing.delete(params.ticket);
        }
      } catch {
        return result("PR workflow configuration, GitHub response, or local state could not be read or written. Do not send or retry an uncertain delivery.");
      }
    },
  });
}
