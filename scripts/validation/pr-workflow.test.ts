import { afterEach, beforeEach, expect, test } from "bun:test";
import { mkdir, mkdtemp, readFile, rm, symlink, unlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import prWorkflow from "../../home/.omp/agent/extensions/pr-workflow";

const prUrl = "https://github.com/example/repo/pull/7";
const channel = "C0123456789";
const ts = "1735000000.100001";
const openHead = "a".repeat(40);
const reviewHead = "b".repeat(40);
const configKey = "OMP_PR_WORKFLOW_CONFIG";
const stateKey = "XDG_STATE_HOME";
const originalConfig = process.env[configKey];
const originalState = process.env[stateKey];
const originalConfigHome = process.env.XDG_CONFIG_HOME;
const main = { cwd: "/", agent: { kind: "main" }, isProjectTrusted: () => true, sessionManager: {
  getSessionId: () => "test",
  getBranch: (): { type: string; customType: string }[] => [],
} };
let scratch: string;

beforeEach(async () => {
  scratch = await mkdtemp(join(tmpdir(), "omp-pr-workflow-"));
  process.env[stateKey] = scratch;
  process.env.XDG_CONFIG_HOME = scratch;
  process.env[configKey] = join(scratch, "routes.json");
  await writeFile(process.env[configKey], JSON.stringify({ "example/repo": { channel } }));
});

afterEach(async () => {
  for (const [key, value] of [[configKey, originalConfig], [stateKey, originalState], ["XDG_CONFIG_HOME", originalConfigHome]]) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  await rm(scratch, { recursive: true, force: true });
});

type ToolResult = { content: { text: string }[]; details?: {
  ticket: string; channel: string; threadTs?: string; message: string; transport: string; workspace?: string; browserUrl?: string; hideLinkPreviews: boolean;
} };
type HookInput = {
  toolName: string; input: { op?: string; draft?: boolean; command?: string; owner?: string; repo?: string; action?: string; body?: string }; isError: boolean;
  content: { type: string; text: string }[]; details?: { exitCode?: number; structuredContent?: unknown };
};
type SetupUI = {
  formDialog: (html: string) => Promise<{ data: Record<string, string> } | undefined>;
  confirm: () => Promise<boolean>;
  notify: (message: string) => void;
};

function session() {
  const remote = { url: prUrl, state: "OPEN", isDraft: false, headRefOid: openHead, body: "", headRefName: "" };
  const messages: string[] = [];
  const warnings: string[] = [];
  let recovery: ((event: unknown, ctx: typeof main & { ui: { notify(message: string): void } }) => Promise<void>) | undefined;
  let shutdown: typeof recovery;
  const mcpTools: { name?: string; mcpServerName: string; mcpToolName: string }[] = [];
  const schema = { optional: () => ({ describe: () => ({}) }) };
  let execute: ((id: string, params: Record<string, string>, signal: undefined, update: undefined, ctx: typeof main) => Promise<ToolResult>) | undefined;
  let hook: ((event: HookInput, ctx: typeof main) => Promise<void>) | undefined;
  let onMessage: ((event: { message: { role: string; customType: string; content: string } }, ctx: typeof main) => Promise<void>) | undefined;
  let beforePrompt: ((event: { reason: string }, ctx: typeof main) =>
    Promise<{ message: { customType: string; content: string; display: boolean } } | undefined>) | undefined;
  let setup: ((args: string, ctx: typeof main & { ui: SetupUI }) => Promise<void>) | undefined;
  prWorkflow({
    zod: { object: () => ({}), enum: () => schema, string: () => schema },
    registerTool: (tool: { execute: typeof execute }) => { execute = tool.execute; },
    registerCommand: (_name: string, command: { handler: typeof setup }) => { setup = command.handler; },
    on(name: string, handler: typeof hook | typeof onMessage | typeof recovery | typeof beforePrompt) {
      if (name === "session_start") recovery = handler as typeof recovery;
      if (name === "session_shutdown") shutdown = handler as typeof shutdown;
      if (name === "tool_result") hook = handler as typeof hook;
      if (name === "message_end") onMessage = handler as typeof onMessage;
      if (name === "before_agent_start") beforePrompt = handler as typeof beforePrompt;
    },
    sendMessage: (message: { content: string }) => { messages.push(message.content); },
    getAllTools: () => mcpTools,
    exec: async (_command: string, args: string[]) => {
      if (args[0] === "api") return args[1] === "orgs/example" || args[1] === "users/example-person"
        ? { code: 0, stdout: `${args[1].split("/")[1]}\n` } : { code: 1, stdout: "" };
      return { code: 0, stdout: args[0] === "repo" ? "example/repo\n" : JSON.stringify(remote) };
    },
  } as unknown as Parameters<typeof prWorkflow>[0]);
  return {
    remote, messages, mcpTools,
    warnings,
    async shutdown() {
      await shutdown?.({}, { ...main, ui: { notify(message) { warnings.push(message); } } });
    },
    async restart(ctx = main) {
      await recovery?.({}, { ...ctx, ui: { notify(message) { warnings.push(message); } } });
    },
    async prompt(reason = "prompt", ctx = main) {
      return (await beforePrompt?.({ reason }, ctx))?.message;
    },
    async report(content: string, customType = "pr-monitor", ctx = main) {
      if (!onMessage) throw new Error("Missing message listener");
      await onMessage({ message: { role: "custom", customType, content } }, ctx);
    },
    async registry(text: string, details?: HookInput["details"]) {
      if (!hook) throw new Error("PR workflow hook is disabled");
      await hook({ toolName: "bash", input: { command: "o2ctl mcp list" }, isError: false,
        content: [{ type: "text", text }], details }, main);
    },
    async setup(ui: SetupUI, repo = "") {
      if (!setup) throw new Error("PR workflow setup command is disabled");
      await setup(repo, { ...main, ui });
    },
    async raw(action: string, params: Record<string, string> = {}, ctx = main) {
      if (!execute) throw new Error("PR workflow tool is disabled");
      return await execute("test", { action, prUrl, ...params }, undefined, undefined, ctx);
    },
    async run(action: string, params: Record<string, string> = {}, ctx = main) {
      if (action === "record_delivery" || action === "release_unsent") {
        await this.raw("begin_delivery", { ticket: params.ticket }, ctx);
      }
      return await this.raw(action, params, ctx);
    },
    async event(overrides: Partial<HookInput> = {}, ctx = main) {
      if (!hook) throw new Error("PR workflow hook is disabled");
      await hook({
        toolName: "github", input: { op: "pr_create" }, isError: false,
        content: [{ type: "text", text: `# Created Pull Request #7: Test\n\nURL: ${prUrl}\nState: OPEN` }],
        ...overrides,
      }, ctx);
    },
  };
}

for (const state of ["MERGED", "CLOSED"]) {
  test(`monitor ${state} ${state === "MERGED" ? "purges matching delivery data" : "preserves delivery data for reopening"}`, async () => {
    const omp = session();
    const share = (await omp.run("share")).details!;
    await omp.run("record_delivery", { ticket: share.ticket, channel, ts });
    omp.remote.headRefOid = reviewHead;
    const reply = (await omp.run("request_rereview", { headSha: reviewHead })).details!;
    await omp.run("record_delivery", { ticket: reply.ticket, channel, ts: "1735000000.100002" });
    const other = prUrl.replace("/7", "/8");
    omp.remote.url = other;
    const otherTicket = (await omp.run("share", { prUrl: other })).details!.ticket;
    const report = `[PR Monitor] [example/repo#7](${prUrl}) — "Test" — ${state}\n- CI: passing\n- Monitor stopped: PR ${state.toLowerCase()}`;
    await omp.report(report, "unrelated");
    await omp.report(report.replace("#7]", "#8]"));
    await omp.report(report.replace(` — ${state}\n`, "\n"));
    await omp.report(report.replace(`PR ${state.toLowerCase()}`, "consecutive poll failures"));
    await omp.report(report, "pr-monitor", { ...main, isProjectTrusted: () => false });
    const dir = join(scratch, "omp-pr-workflow", "example", "repo");
    expect(JSON.parse(await readFile(join(dir, "7", `${reviewHead}.receipt.json`), "utf8")).channel).toBe(channel);
    await omp.report(report);
    await omp.report(report);
    if (state === "MERGED") {
      await expect(readFile(join(dir, "7", "opened.receipt.json"))).rejects.toMatchObject({ code: "ENOENT" });
      await expect(readFile(join(dir, "7", `${reviewHead}.claim.json`))).rejects.toMatchObject({ code: "ENOENT" });
      // A separate session can still have an OPEN observation when cleanup runs.
      expect((await session().run("share")).content[0].text).toContain("PR is merged");
    } else {
      omp.remote.url = prUrl;
      expect((await omp.run("share")).content[0].text).toContain("Already sent");
      expect(JSON.parse(await readFile(join(dir, "7", "opened.receipt.json"), "utf8")).ts).toBe(ts);
      expect(JSON.parse(await readFile(join(dir, "7", `${reviewHead}.receipt.json`), "utf8")).channel).toBe(channel);
    }
    omp.remote.url = other;
    expect((await omp.run("share", { prUrl: other })).details?.ticket).toBe(otherTicket);
    expect(JSON.parse(await readFile(process.env[configKey]!, "utf8"))["example/repo"].channel).toBe(channel);
  });
}

test("a killed lock owner does not block reservations or merge cleanup", async () => {
  const omp = session();
  const dir = join(scratch, "omp-pr-workflow", "example", "repo", "7");
  const holdAndKill = async () => {
    const child = Bun.spawn([
      process.execPath, "-e",
      'import { Database } from "bun:sqlite"; const lock = new Database(process.argv[1]); lock.run("BEGIN IMMEDIATE"); console.log("locked"); await Bun.stdin.text();',
      `${dir}.lock.sqlite`,
    ], { stdin: "pipe", stdout: "pipe" });
    const reader = child.stdout.getReader();
    try {
      expect(new TextDecoder().decode((await reader.read()).value)).toContain("locked");
    } finally {
      child.kill("SIGKILL");
      reader.releaseLock();
      await child.exited;
    }
  };
  await mkdir(join(dir, ".."), { recursive: true });
  await holdAndKill();
  expect((await omp.run("share")).details?.ticket).toBeDefined();
  await holdAndKill();
  await omp.report(`[PR Monitor] [example/repo#7](${prUrl}) — "Test" — MERGED\n- Monitor stopped: PR merged`);
  await expect(readFile(join(dir, "opened.claim.json"))).rejects.toMatchObject({ code: "ENOENT" });
});

test("manual flush cleans terminal reports only, including mixed flush-all results and the shell bridge", async () => {
  const omp = session();
  const report = (n: number, state: string) =>
    `[PR Monitor] [example/repo#${n}](https://github.com/example/repo/pull/${n}) — "Test" — ${state}\n- Monitor stopped: PR ${state.toLowerCase()}`;
  const dir = join(scratch, "omp-pr-workflow", "example", "repo");
  for (const n of [7, 8, 9]) {
    omp.remote.url = `https://github.com/example/repo/pull/${n}`;
    await omp.run("share", { prUrl: omp.remote.url });
  }
  const merged = report(7, "MERGED");
  const flush = { toolName: "pr_monitor", input: { action: "flush" }, content: [{ type: "text", text: merged }] };
  await omp.event({ ...flush, input: { action: "stop" } });
  await omp.event({ ...flush, isError: true });
  await omp.event({ ...flush, content: [{ type: "text", text: `${merged}\n(note: refresh failed — stale data)` }] });
  const claim = (n: number) => readFile(join(dir, String(n), "opened.claim.json"), "utf8");
  expect(JSON.parse(await claim(7)).channel).toBe(channel);
  await omp.event({ ...flush, content: [{ type: "text", text: `${merged}\n\nexample/repo#8: flush failed\n\n${report(9, "CLOSED")}` }] });
  await expect(claim(7)).rejects.toMatchObject({ code: "ENOENT" });
  expect(JSON.parse(await claim(9)).channel).toBe(channel);
  expect(JSON.parse(await claim(8)).channel).toBe(channel);
  await omp.event({ toolName: "bash", input: { command: "pr_monitor flush --pr example/repo#8" },
    content: [{ type: "text", text: report(8, "MERGED") }] });
  await expect(claim(8)).rejects.toMatchObject({ code: "ENOENT" });
});

test("detects successful standalone gh PR creation without accepting drafts or unrelated output", async () => {
  const omp = session();
  const command = 'gh pr create -R example/repo --title "Test PR" --body "Summary"';
  const notify = (cmd: string, text = prUrl, isError = false) => omp.event({
    toolName: "bash", input: { command: cmd }, content: [{ type: "text", text }], isError,
  });
  omp.remote.isDraft = true;
  await notify(`${command} --dr'a'ft`);
  await notify(`${command} -d`);
  omp.remote.isDraft = false;
  await notify(`${command} | cat`);
  await notify(`echo ${command}`);
  await notify("gh pr view 7");
  await notify(command, `${prUrl}\nnot a receipt`);
  await notify(command, prUrl, true);
  await notify('gh pr create --title "$(echo dynamic)" --body "Summary"');
  await notify(`${command} # '\necho '\nhttps://example.test'`);
  expect(omp.messages).toEqual([]);
  await notify(command, `${prUrl}\n`);
  await notify(`gh pr create --title "Fix A & B" --body '### Summary\n- Fix A | B\n- Keep the existing behavior'`);
  await notify(String.raw`gh pr create --title "Fix \"A\" & B" --body "Summary"`);
  await notify(String.raw`gh pr create --title "Fix C:\Temp path" --body "Summary"`);
  omp.remote.url = prUrl.replace("/example/repo/", "/Example/Repo/");
  await notify('gh pr create --title "--draft" --body "Summary"');
  expect(omp.messages).toEqual(Array(5).fill(`PR created: ${prUrl}. Read skill://pr-workflow to handle the opt-in Slack share.`));
});

test("preview suppression is opt-in, inherited, and can be disabled by the repository", async () => {
  const omp = session();
  expect((await omp.run("share")).details?.hideLinkPreviews).toBe(false);
  const path = process.env[configKey]!;
  await writeFile(path, JSON.stringify({ "example/*": { channel, hideLinkPreviews: true } }));
  const opening = (await omp.run("share")).details!;
  expect(opening.hideLinkPreviews).toBe(true);
  await omp.run("record_delivery", { ticket: opening.ticket, channel, ts });
  omp.remote.headRefOid = reviewHead;
  expect((await omp.run("request_rereview", { headSha: reviewHead })).details?.hideLinkPreviews).toBe(true);
  await writeFile(path, JSON.stringify({
    "example/*": { channel, hideLinkPreviews: true },
    "example/repo": { hideLinkPreviews: false },
  }));
  expect((await omp.run("request_rereview", { headSha: reviewHead })).details?.hideLinkPreviews).toBe(false);
});

test("saving only the preview preference retains inherited routing", async () => {
  const path = process.env[configKey]!;
  const owner = { channel };
  await writeFile(path, JSON.stringify({ "example/*": owner }));
  const omp = session();
  await omp.setup({
    async formDialog() { return { data: { mode: "inherit", channel: "", previewMode: "hide" } }; },
    async confirm() { throw new Error("No previous override to replace"); },
    notify() {},
  }, "example/repo");
  expect(JSON.parse(await readFile(path, "utf8"))).toEqual({
    "example/*": owner, "example/repo": { hideLinkPreviews: true },
  });
  expect((await omp.run("share")).details).toMatchObject({ channel, hideLinkPreviews: true });
  await omp.setup({
    async formDialog(html) {
      expect(html).toContain('value="inherit" selected>Use organization default');
      return { data: { mode: "inherit", channel: "", previewMode: "inherit" } };
    },
    async confirm() { return true; },
    notify() {},
  }, "example/repo");
  expect(JSON.parse(await readFile(path, "utf8"))).toEqual({ "example/*": owner });
  await omp.setup({
    async formDialog(html) {
      expect(html.match(/>Keep Slack defaults<\/option>/g)).toHaveLength(1);
      return undefined;
    },
    async confirm() { return false; },
    notify() {},
  }, "org example");
});

test("detects a standalone gh create with a literal PR body on stdin, but not a command chain", async () => {
  const omp = session();
  const header = 'gh pr create --repo example/repo --base main --head feature --title "Fix trigger" --body-file -';
  const command = `${header} <<'PR_BODY'\n## Summary\n- Keep $variables and \`commands\` literal\nPR_BODY`;
  const notify = (command: string, text = `${prUrl}\n`) => omp.event({
    toolName: "bash", input: { command }, content: [{ type: "text", text }],
  });
  await notify(`git push && pr_url=$(${command}\n) && printf '%s\\n' "$pr_url" && pr_monitor start --pr "$pr_url"`);
  await notify(`${command}\nprintf '%s\\n' "${prUrl}"\nPR_BODY`);
  await notify(`${header} <<PR_BODY\n$(echo dynamic)\nPR_BODY`);
  await notify(`${header} <<'PR_BODY' && echo unrelated\n## Summary\nPR_BODY`);
  await notify(`${header} # not a heredoc <<'PR_BODY'\nprintf '%s\\n' "${prUrl}"\nPR_BODY`);
  await notify(command, `hint: Review the pull request\n${prUrl}\n${prUrl.replace("/7", "/8")}\n`);
  await notify(command, `${prUrl}\nhint: GitHub CLI guidance\n  ${prUrl.replace("/7", "/8")}\n`);
  expect(omp.messages).toEqual([]);

  await notify(command, `hint: Review the pull request\n${prUrl}\nhint: Use the PR page to check status\n`);
  await notify(command, `${prUrl}\nhint: if you need to wait, use this instead of polling:\n` +
    `    gh event listen --resource ${prUrl}\n  - It prints the first event.\n`);
  expect(omp.messages).toEqual(Array(2).fill(`PR created: ${prUrl}. Read skill://pr-workflow to handle the opt-in Slack share.`));
});

test("gives PR creation guidance once per trusted main conversation branch before tools run", async () => {
  const omp = session();
  const message = await omp.prompt();
  expect(message?.content).toContain("standalone gh pr create");
  expect(message?.content).toContain("start pr_monitor afterward");
  expect(message?.display).toBe(false);
  expect(await omp.prompt("prompt", { ...main, sessionManager: {
    ...main.sessionManager,
    getBranch: () => [{ type: "custom_message", customType: message!.customType }],
  } })).toBeUndefined();
  expect(await omp.prompt("prompt", { ...main, agent: { kind: "worker" } })).toBeUndefined();
  expect(await omp.prompt("prompt", { ...main, isProjectTrusted: () => false })).toBeUndefined();
});

test("GitHub MCP create accepts structured and text receipts but rejects lookalikes, drafts, and mismatched repositories", async () => {
  const omp = session();
  const toolName = "mcp__github_create_pull_request";
  const tool = { name: toolName, mcpServerName: "github", mcpToolName: "create_pull_request" };
  const input = { owner: "Example", repo: "repo" };
  const receipt = { html_url: prUrl };
  const event = { toolName, input, content: [{ type: "text", text: JSON.stringify(receipt) }] };
  await omp.event(event);
  omp.mcpTools.push(tool);
  await omp.event({ ...event, isError: true });
  await omp.event({ ...event, input: { ...input, draft: true } });
  await omp.event({ ...event, input: { ...input, repo: "other" } });
  await omp.event({ ...event, details: { structuredContent: { ...receipt, draft: true } } });
  await omp.event({ ...event, details: { structuredContent: { ...receipt, number: 8 } } });
  expect(omp.messages).toEqual([]);
  await omp.event(event);
  await omp.event({ ...event, content: [], details: { structuredContent: receipt } });
  expect(omp.messages).toEqual(Array(2).fill(`PR created: ${prUrl}. Read skill://pr-workflow to handle the opt-in Slack share.`));
});

test("shell bridge accepts a successful positional GitHub MCP create receipt, never arbitrary PR links", async () => {
  const omp = session();
  const command = "mcp-github create_pull_request example repo title feature main";
  const event = { toolName: "bash", input: { command }, content: [{ type: "text", text: JSON.stringify({ html_url: prUrl }) }] };
  await omp.event({ ...event, input: { command: "mcp-github pull_request_read get example repo 7" } });
  await omp.event({ ...event, input: { command: `${command} --draft` } });
  await omp.event({ ...event, details: { exitCode: 1 } });
  await omp.event({ ...event, content: [{ type: "text", text: prUrl }] });
  expect(omp.messages).toEqual([]);
  await omp.event(event);
  expect(omp.messages).toEqual([`PR created: ${prUrl}. Read skill://pr-workflow to handle the opt-in Slack share.`]);
});

test("a recent matching GitHub MCP read verifies one delivery without starting a share or needing CLI access", async () => {
  const omp = session();
  omp.remote.state = "CLOSED";
  const read = {
    toolName: "bash", input: { command: "mcp-github pull_request_read get example repo 7" },
    content: [{ type: "text", text: JSON.stringify({ html_url: prUrl, state: "open", draft: false, head: { sha: openHead } }) }],
  };
  await omp.event({ ...read, input: { command: "mcp-github pull_request_read get example repo 8" } });
  expect((await omp.run("share")).details).toBeUndefined();
  await omp.event(read);
  expect(omp.messages).toEqual([]);
  const share = await omp.run("share");
  expect(share.details?.channel).toBe(channel);
  await omp.run("release_unsent", { ticket: share.details!.ticket });
  expect((await omp.run("share")).details).toBeUndefined();
});

test("successful monitor replies request Slack re-review even at the original head", async () => {
  const omp = session();
  const reply = {
    toolName: "pr_monitor", input: { action: "reply", body: "반영했습니다." },
    content: [{ type: "text", text: `Replied on thread PRRT_1: ${prUrl}#discussion_r123` }],
  };
  await omp.event(reply);
  const opening = (await omp.run("share")).details!;
  await omp.run("record_delivery", { ticket: opening.ticket, channel, ts });
  await omp.event({ ...reply, isError: true });
  await omp.event({ ...reply, content: [{ type: "text", text: "Cannot reply on example/repo#7: error" }] });
  expect(omp.messages).toEqual([]);
  await Promise.all([omp.event(reply), omp.event(reply)]);
  expect(omp.messages).toHaveLength(1);
  expect(omp.messages[0]).toContain(`${prUrl}#discussion_r123`);
  expect(omp.messages[0]).toContain(`Slack re-review is queued for ${prUrl} at ${openHead}`);
  await omp.event({ ...reply, input: { action: "reply", body: "Not addressed" },
    content: [{ type: "text", text: `Replied on thread PRRT_2: ${prUrl}#discussion_r456` }] });
  expect(omp.messages).toHaveLength(1);
  expect(omp.messages[0]).toContain("Do not wait for CI or require a new commit");
  const restarted = session();
  await restarted.restart();
  expect(restarted.messages).toHaveLength(0);
  const marker = join(scratch, "omp-pr-workflow", "example", "repo", "7", `${openHead}.rereview.json`);
  const queued = JSON.parse(await readFile(marker, "utf8"));
  expect(queued.status).toBe("pending");
  // The scheduled follow-up was never consumed. A normal prompt must carry the job itself.
  expect((await omp.prompt())?.content).toContain(`Slack re-review is queued for ${prUrl} at ${openHead}`);
  expect(JSON.parse(await readFile(marker, "utf8")).owner.turn).toBeTruthy();
  const failure = { headSha: openHead, reason: "Thread composer unavailable" };
  expect((await restarted.raw("report_rereview_failure", failure)).content[0].text).toContain("Only the scheduled owner");
  const child = Bun.spawn([process.execPath, "-e", ""], { stdout: "ignore" });
  await child.exited;
  await writeFile(marker, JSON.stringify({ ...queued, owner: { ...queued.owner, pid: child.pid } }));
  const competitor = session();
  await Promise.all([restarted.restart(), competitor.restart()]);
  expect(restarted.messages.length + competitor.messages.length).toBe(1);
  const recoveredOwner = restarted.messages.length ? restarted : competitor;
  await recoveredOwner.raw("report_rereview_failure", failure);
  expect(JSON.parse(await readFile(marker, "utf8"))).toMatchObject({
    status: "failed", reason: "Thread composer unavailable",
  });
  const claim = await omp.run("request_rereview", { headSha: openHead });
  expect(claim.details?.threadTs).toBe(ts);
  const next = session();
  const shell = {
    toolName: "bash", input: { command: "pr_monitor --action reply --pr example/repo#7 --body 'Addressed in bbbbbbb: fixed it'" },
    content: [{ type: "text", text: `Posted a PR comment on example/repo#7: ${prUrl}#issuecomment-123` }],
  };
  await next.event(shell);
  expect(next.messages).toHaveLength(0);
  const recovered = await next.raw("request_rereview", { headSha: openHead });
  expect(recovered.details?.ticket).toBe(claim.details?.ticket);
  expect((await omp.raw("begin_delivery", { ticket: recovered.details!.ticket })).content[0].text)
    .toContain("send once now");
  await next.event({ ...shell, content: [{ type: "text", text: `Posted a PR comment on example/repo#7: ${prUrl}#issuecomment-124` }] });
  expect(next.messages).toHaveLength(0);
  next.remote.headRefOid = "c".repeat(40);
  await next.event({ ...shell, input: { command: "pr_monitor reply --pr example/repo#7 --body '수정 완료'" },
    content: [{ type: "text", text: `Posted a PR comment on example/repo#7: ${prUrl}#issuecomment-125` }] });
  expect(next.messages).toHaveLength(1);
  const switched = { ...main, sessionManager: { ...main.sessionManager, getSessionId: () => "switched" } };
  await next.restart(switched);
  expect(next.messages).toHaveLength(2);
  const started = await next.raw("request_rereview", { headSha: next.remote.headRefOid }, switched);
  const start = { ticket: started.details!.ticket };
  expect((await next.raw("begin_delivery", start)).content[0].text).toContain("another session");
  expect((await next.raw("begin_delivery", start, switched)).content[0].text).toContain("send once now");
  const afterStart = session();
  await afterStart.restart();
  expect(afterStart.messages).toEqual([]);
  expect(afterStart.warnings[0]).toContain("may already have started");
  await next.run("record_delivery", { ticket: recovered.details!.ticket, channel, ts: "1735000000.100002" });
  await expect(readFile(marker)).rejects.toMatchObject({ code: "ENOENT" });
});

for (const state of ["unstarted", "started", "orphaned", "released"]) {
  test(`recovers failed re-reviews only when known unsent: ${state}`, async () => {
    const original = session();
    const opening = (await original.run("share")).details!;
    await original.run("record_delivery", { ticket: opening.ticket, channel, ts });
    await original.event({
      toolName: "pr_monitor", input: { action: "reply" },
      content: [{ type: "text", text: `Replied on thread PRRT_1: ${prUrl}#discussion_r123` }],
    });
    const { ticket } = (await original.raw("request_rereview", { headSha: openHead })).details!;
    const start = { ticket };
    if (state !== "unstarted") {
      expect((await original.raw("begin_delivery", start)).content[0].text).toContain("send once now");
    }
    const dir = join(scratch, "omp-pr-workflow", "example", "repo", "7");
    const claimPath = join(dir, `${openHead}.claim.json`);
    if (state === "orphaned") {
      await unlink(claimPath);
    } else if (state === "released") {
      const predecessor = "00000000-0000-4000-8000-000000000000";
      const redirect = join(dir, `${openHead}.${predecessor}.started`);
      const active = JSON.parse(await readFile(claimPath, "utf8"));
      await mkdir(redirect);
      await writeFile(join(redirect, "next.json"), JSON.stringify(active));
      await writeFile(claimPath, JSON.stringify({ ...active, ticket: `${ticket.split("/").slice(0, -1).join("/")}/${predecessor}` }));
      expect((await original.raw("release_unsent", start)).content[0].text).toContain("released");
    }
    const failure = await original.raw("report_rereview_failure", {
      headSha: openHead, reason: "Could not verify Slack delivery",
    });
    if (state === "unstarted" || state === "started") {
      expect((await original.raw("begin_delivery", start)).content[0].text).toContain("failed");
    }
    const replacement = session();
    const retry = await replacement.raw("request_rereview", { headSha: openHead });
    if (state === "started" || state === "orphaned") {
      expect(failure.content[0].text).toContain("an uncertain delivery must not be retried");
      expect(retry.content[0].text).toContain("do not resend until reconciled");
      expect(retry.details).toBeUndefined();
    } else {
      expect(failure.content[0].text).toContain("failed before delivery started");
      expect(retry.details?.threadTs).toBe(ts);
      if (state === "unstarted") expect(retry.details?.ticket).toBe(ticket);
      else expect(retry.details?.ticket).not.toBe(ticket);
      const contender = session();
      const results = await Promise.all([original, replacement, contender].map(omp =>
        omp.raw("begin_delivery", { ticket: retry.details!.ticket }).then(r => r.content[0].text)));
      expect(results[1]).toBe("Delivery started; send once now.");
      expect(results.filter(text => text === "Delivery started; send once now.")).toHaveLength(1);
    }
  });
}

test("reload hands off an unstarted job even beside a malformed marker", async () => {
  const outgoing = session();
  const opening = (await outgoing.run("share")).details!;
  await outgoing.run("record_delivery", { ticket: opening.ticket, channel, ts });
  await outgoing.event({
    toolName: "pr_monitor", input: { action: "reply" },
    content: [{ type: "text", text: `Replied on thread PRRT_1: ${prUrl}#discussion_r123` }],
  });
  const dir = join(scratch, "omp-pr-workflow", "example", "repo", "7");
  await writeFile(join(dir, `${"0".repeat(40)}.rereview.json`), "{");
  const damagedHead = "1".repeat(40);
  await writeFile(join(dir, `${damagedHead}.rereview.json`), JSON.stringify({ status: "pending", replyUrl: `${prUrl}#discussion_r123` }));
  await writeFile(join(dir, `${damagedHead}.claim.json`), "{");
  await outgoing.shutdown();
  const replacement = session();
  await replacement.restart();
  expect(replacement.warnings).toContain(`Ignoring malformed Slack re-review record for ${prUrl} at ${"0".repeat(40)}.`);
  expect(replacement.warnings).toContain(`Could not inspect Slack re-review for ${prUrl} at ${damagedHead}; do not resend until reconciled.`);
  expect(replacement.messages).toHaveLength(1);
  const claim = await replacement.raw("request_rereview", { headSha: openHead });
  expect(claim.details?.threadTs).toBe(ts);
  expect((await replacement.raw("begin_delivery", { ticket: claim.details!.ticket })).content[0].text).toContain("send once now");
});

test("dispatches only for configured repositories and successful native creation in a trusted main session", async () => {
  const activePath = process.env[configKey];
  delete process.env[configKey];
  const unconfigured = session();
  await unconfigured.event();
  expect(unconfigured.messages).toEqual([]);
  expect((await unconfigured.run("share")).details).toBeUndefined();
  process.env[configKey] = activePath;
  const omp = session();
  await omp.event({ toolName: "bash" });
  await omp.event({ isError: true });
  await omp.event({ input: { op: "pr_update" } });
  await omp.event({ input: { op: "pr_create", draft: true } });
  await omp.event({}, { ...main, agent: { kind: "sub" } });
  await omp.event({}, { ...main, isProjectTrusted: () => false });
  await omp.event({ content: [{ type: "text", text: `# Created Pull Request #8: Test\n\nURL: ${prUrl}` }] });
  await omp.event({ content: [{ type: "text", text: "# Created Pull Request #7: Test\n\nURL: https://github.com/example/unmapped/pull/7" }] });
  expect(omp.messages).toEqual([]);
  await omp.event();
  expect(omp.messages).toEqual([`PR created: ${prUrl}. Read skill://pr-workflow to handle the opt-in Slack share.`]);
});

test("shares once across sessions and requests re-review only on the recorded thread for a new verified head", async () => {
  const first = session();
  const second = session();
  const prepared = (await first.run("share")).details!;
  expect(prepared.message).toBe(`PR for review: ${prUrl}`);
  const { ticket } = prepared;
  expect((await second.run("share")).details?.ticket).toBe(ticket);
  expect((await second.raw("record_delivery", { ticket, channel, ts })).content[0].text).toContain("has not started");
  const starts = await Promise.all([first.raw("begin_delivery", { ticket }), second.raw("begin_delivery", { ticket })]);
  expect(starts.filter(r => r.content[0].text === "Delivery started; send once now.")).toHaveLength(1);
  expect((await first.run("record_delivery", { ticket, channel: "C999", ts })).content[0].text).toContain("does not match");
  expect((await second.run("share")).details).toBeUndefined();
  await first.run("record_delivery", { ticket, channel, ts });
  expect((await second.run("share")).content[0].text).toContain("Already sent");
  first.remote.headRefOid = reviewHead;
  expect((await first.run("request_rereview", { headSha: openHead })).content[0].text).toContain("PR head changed");
  const rereview = await first.run("request_rereview", { headSha: reviewHead });
  expect(rereview.details).toMatchObject({ channel, threadTs: ts });
  await first.run("record_delivery", { ticket: rereview.details!.ticket, channel, ts: "1735000000.100002" });
  expect((await first.run("request_rereview", { headSha: reviewHead })).content[0].text).toContain("Already sent");
});

test("replaces a lost unstarted share at a new head without reviving a started ticket", async () => {
  const first = session();
  const lost = (await first.raw("share")).details!;
  const retry = session();
  retry.remote.headRefOid = reviewHead;
  const replacement = (await retry.raw("share")).details!;
  expect(replacement.head).toBe(reviewHead);
  expect(replacement.ticket).not.toBe(lost.ticket);
  expect((await first.raw("begin_delivery", { ticket: lost.ticket })).content[0].text).toContain("not active");
  expect((await retry.raw("begin_delivery", { ticket: replacement.ticket })).content[0].text).toContain("send once now");
  retry.remote.headRefOid = openHead;
  expect((await retry.raw("share")).details).toBeUndefined();
});

test("recovers an interrupted replacement without starting the old ticket", async () => {
  const omp = session();
  const { ticket } = (await omp.raw("share")).details!;
  const dir = join(scratch, "omp-pr-workflow", "example", "repo", "7");
  await mkdir(join(dir, `opened.${ticket.split("/").at(-1)}.started`));
  const retry = session();
  retry.remote.headRefOid = reviewHead;
  const newTicket = (await retry.raw("share")).details!.ticket;
  expect(newTicket).not.toBe(ticket);
  expect((await session().raw("begin_delivery", { ticket })).content[0].text).toContain("not active");
  expect((await retry.raw("share")).details?.ticket).toBe(newTicket);
  expect((await retry.raw("begin_delivery", { ticket: newTicket })).content[0].text).toContain("send once now");
  expect((await retry.raw("share")).details).toBeUndefined();
});

test("does not claim drafts or post to a replacement channel; definite non-delivery can be retried", async () => {
  const omp = session();
  omp.remote.isDraft = true;
  expect((await omp.run("share")).details).toBeUndefined();
  omp.remote.isDraft = false;
  expect((await omp.run("request_rereview", { headSha: openHead })).content[0].text).toContain("No recorded Slack thread");
  const first = (await omp.run("share")).details!;
  await omp.run("release_unsent", { ticket: first.ticket });
  const retry = (await omp.run("share")).details!;
  expect(retry.ticket).not.toBe(first.ticket);
  await omp.run("record_delivery", { ticket: retry.ticket, channel, ts });
  await writeFile(process.env[configKey]!, JSON.stringify({ "example/repo": { channel: "C999" } }));
  omp.remote.headRefOid = reviewHead;
  expect((await omp.run("request_rereview", { headSha: reviewHead })).content[0].text).toContain("No recorded Slack thread");
});

test("renders per-repository share and re-review templates into the exact delivery message", async () => {
  const templates = {
    share: "Review {{repo}} #{{pr_number}}\n{{pr_url}}",
    request_rereview: "Re-review {{head_sha}} for {{pr_url}}",
  };
  await writeFile(process.env[configKey]!, JSON.stringify({ "example/repo": { channel, templates } }));
  const omp = session();
  const share = (await omp.run("share")).details!;
  expect(share.message).toBe(`Review example/repo #7\n${prUrl}`);
  await omp.run("record_delivery", { ticket: share.ticket, channel, ts });
  omp.remote.headRefOid = reviewHead;
  const rereview = (await omp.run("request_rereview", { headSha: reviewHead })).details!;
  expect(rereview).toMatchObject({ message: `Re-review ${reviewHead} for ${prUrl}`, threadTs: ts });
});

test("looks up the effective route prompt without claiming or rendering it in Slack", async () => {
  const path = process.env[configKey]!;
  const ownerPrompt = "Lead with customer impact.";
  const repoPrompt = "Name the changed API.";
  const templates = { share: "{{description}}", request_rereview: "{{description}}" };
  const routes = {
    "example/*": { channel, descriptionPrompt: ownerPrompt, templates },
    "example/repo": { descriptionPrompt: ` ${repoPrompt} ` },
    "example/inherits": { descriptionPrompt: " " },
    "example/blocked": null,
    "example/invalid": { descriptionPrompt: 123 },
    "example/over-limit": { descriptionPrompt: "x".repeat(3001) },
  };
  await writeFile(path, JSON.stringify(routes));
  const omp = session();
  const lookup = (repo = "repo", ctx = main) => omp.raw("description_prompt", { prUrl: prUrl.replace("/repo/", `/${repo}/`) }, ctx);
  expect(await lookup()).toMatchObject({ content: [{ text: expect.stringContaining(repoPrompt) }], details: undefined });
  expect((await lookup()).content[0].text).not.toContain(ownerPrompt);
  expect((await lookup("inherits")).content[0].text).toContain(ownerPrompt);
  for (const repo of ["blocked", "invalid", "over-limit"]) {
    expect((await lookup(repo)).content[0].text).toContain("No Slack route");
  }
  expect((await lookup("repo", { ...main, isProjectTrusted: () => false })).content[0].text).not.toContain(repoPrompt);
  expect((await lookup("repo", { ...main, agent: { kind: "task" } })).content[0].text).not.toContain(repoPrompt);
  const dir = join(scratch, "omp-pr-workflow", "example", "repo", "7");
  await expect(readFile(join(dir, "opened.claim.json"))).rejects.toMatchObject({ code: "ENOENT" });
  const opening = (await omp.run("share", { description: "The API includes status." })).details!;
  expect(opening.message).toBe("The API includes status.");
  await omp.run("record_delivery", { ticket: opening.ticket, channel, ts });
  omp.remote.headRefOid = reviewHead;
  expect((await lookup()).content[0].text).toContain(repoPrompt);
  expect((await omp.run("request_rereview", { headSha: reviewHead, description: "Renamed the status field." })).details)
    .toMatchObject({ threadTs: ts, message: "Renamed the status field." });
  await writeFile(path, JSON.stringify({ "example/repo": { channel } }));
  expect((await lookup()).content[0].text).toContain("No Slack description prompt is configured");
});

test("setup saves and clears a repository prompt while inheriting the Slack route", async () => {
  const path = process.env[configKey]!;
  const owner = { channel, descriptionPrompt: "Account guidance." };
  const repoPrompt = "Repository guidance.";
  await writeFile(path, JSON.stringify({ "example/*": owner }));
  const omp = session();
  let input = repoPrompt;
  const ui = {
    async formDialog(html: string) {
      expect(html).toContain('value="inherit" selected');
      if (!input) expect(html).toContain(`${repoPrompt}</textarea>`);
      return { data: { mode: "inherit", channel: "", descriptionPrompt: input } };
    },
    async confirm() { throw new Error("Editing summary guidance does not replace the inherited route"); },
    notify() {},
  };
  await omp.setup(ui, "example/repo");
  expect(JSON.parse(await readFile(path, "utf8"))).toEqual({
    "example/*": owner, "example/repo": { descriptionPrompt: repoPrompt },
  });
  expect((await omp.run("description_prompt")).content[0].text).toContain(repoPrompt);
  expect((await omp.run("share")).details?.channel).toBe(channel);
  input = "";
  await omp.setup(ui, "example/repo");
  expect(JSON.parse(await readFile(path, "utf8"))).toEqual({ "example/*": owner });
  expect((await omp.run("description_prompt")).content[0].text).toContain(owner.descriptionPrompt);
});

test("rejects invalid templates without reserving a delivery", async () => {
  const omp = session();
  for (const share of ["{{unknown}}", "{{pr_url", "", "x".repeat(3001), null]) {
    await writeFile(process.env[configKey]!, JSON.stringify({ "example/repo": { channel, templates: { share } } }));
    const failure = await omp.run("share");
    expect(failure.details).toBeUndefined();
    expect(failure.content[0].text).toContain("Invalid Slack template");
  }
  await writeFile(process.env[configKey]!, JSON.stringify({ "example/repo": { channel } }));
  expect((await omp.run("share")).details?.message).toBe(`PR for review: ${prUrl}`);
});

test("setup detects the repository, validates a pasted Slack link, and saves to the default location", async () => {
  delete process.env[configKey];
  const omp = session();
  const forms: string[] = [];
  const notices: string[] = [];
  await omp.setup({
    async formDialog(html) {
      forms.push(html);
      return { data: { mode: "custom", channel: forms.length === 1 ? "https://lookalike.invalid/archives/C123" :
        `https://app.slack.com/client/T0123/${channel}`, share: "Review & discuss: {{pr_url}}", descriptionPrompt: " Explain <impact>. " } };
    },
    async confirm() { throw new Error("Saving a valid route must not ask to disable it"); },
    notify(message) { notices.push(message); },
  });
  expect(forms[0]).toContain("example/repo");
  expect(forms[1]).toContain("Enter a Slack channel link");
  expect(forms[1]).toContain("Review &amp; discuss:");
  expect(forms[1]).toContain("Explain &lt;impact&gt;.");
  expect(notices).toEqual([`Slack route saved for example/repo (${channel}).`]);
  const stored = JSON.parse(await readFile(join(scratch, "omp-pr-workflow", "routes.json"), "utf8"));
  expect(stored).toEqual({ "example/repo": { channel, descriptionPrompt: "Explain <impact>.", templates: { share: "Review & discuss: {{pr_url}}" } } });
  expect((await omp.run("description_prompt")).content[0].text).toContain("Explain <impact>.");
  expect((await omp.run("share")).details?.message).toBe(`Review & discuss: ${prUrl}`);
});

test("setup cancel or declined disable does not overwrite routes; confirmed disable preserves other repositories", async () => {
  const original = { "example/repo": { channel }, "example/other": { channel: "C999" } };
  const path = process.env[configKey]!;
  await writeFile(path, JSON.stringify(original));
  const omp = session();
  await omp.setup({
    async formDialog() { return undefined; },
    async confirm() { throw new Error("Cancel should not ask for confirmation"); },
    notify() {},
  }, "example/repo");
  await omp.setup({
    async formDialog() { return { data: { mode: "block", channel: "" } }; },
    async confirm() { return false; },
    notify() {},
  }, "example/repo");
  expect(JSON.parse(await readFile(path, "utf8"))).toEqual(original);
  await omp.setup({
    async formDialog() { return { data: { mode: "block", channel: "" } }; },
    async confirm() { return true; },
    notify() {},
  }, "example/repo");
  expect(JSON.parse(await readFile(path, "utf8"))).toEqual({ "example/repo": null, "example/other": { channel: "C999" } });
});

test("routes only the exact configured organization and respects repository overrides and blocks", async () => {
  const path = process.env[configKey]!;
  await writeFile(path, JSON.stringify({
    "example/*": { channel, templates: { share: "Company review: {{pr_url}}" } },
    "example/override": { channel: "C999" },
    "example/blocked": null,
    "example/malformed": { channel: "invalid" },
  }));
  const omp = session();
  expect((await omp.run("share")).details).toMatchObject({ channel, message: `Company review: ${prUrl}` });
  await omp.event();
  expect(omp.messages).toHaveLength(1);
  omp.remote.url = "https://github.com/example/override/pull/7";
  expect((await omp.run("share", { prUrl: omp.remote.url })).details).toMatchObject({
    channel: "C999", message: `Company review: ${omp.remote.url}`,
  });
  for (const repo of ["example/blocked", "example/malformed", "example-extra/repo", "personal/repo"]) {
    omp.remote.url = `https://github.com/${repo}/pull/7`;
    await omp.event({ content: [{ type: "text", text: `# Created Pull Request #7: Test\n\nURL: ${omp.remote.url}` }] });
    expect((await omp.run("share", { prUrl: omp.remote.url })).details).toBeUndefined();
  }
  expect(omp.messages).toHaveLength(1);
});

test("organization setup requires a verified organization and explicit confirmation; inherit removes the repository block", async () => {
  const path = process.env[configKey]!;
  await writeFile(path, JSON.stringify({ "example/repo": null }));
  const omp = session();
  let approved = false;
  let confirmations = 0;
  const notices: string[] = [];
  const orgUI = {
    async formDialog(html: string) {
      expect(html).toContain("applies to every repository");
      return { data: { channel, share: "Org PR: {{pr_url}}" } };
    },
    async confirm() { confirmations++; return approved; },
    notify(message: string) { notices.push(message); },
  };
  await omp.setup(orgUI, "org personal");
  expect(notices[0]).toContain("Could not verify personal");
  expect(confirmations).toBe(0);
  await omp.setup(orgUI, "org example");
  expect(JSON.parse(await readFile(path, "utf8"))).toEqual({ "example/repo": null });
  expect(confirmations).toBe(1);
  approved = true;
  await omp.setup(orgUI, "org Example");
  expect(JSON.parse(await readFile(path, "utf8"))).toEqual({
    "example/repo": null,
    "example/*": { channel, templates: { share: "Org PR: {{pr_url}}" } },
  });
  expect((await omp.run("share")).details).toBeUndefined();
  await omp.setup({
    async formDialog(html) {
      expect(html).toContain('value="block" selected');
      return { data: { mode: "inherit", channel: "" } };
    },
    async confirm() { return true; },
    notify() {},
  }, "example/repo");
  expect((await omp.run("share")).details?.channel).toBe(channel);
  await writeFile(path, JSON.stringify({ "example/*": { channel }, "example/override": { channel: "C999" } }));
  await omp.setup({
    async formDialog() { return { data: { channel: "" } }; },
    async confirm() { return true; },
    notify() {},
  }, "org example");
  expect(JSON.parse(await readFile(path, "utf8"))).toEqual({ "example/override": { channel: "C999" } });
});

test("requires confirmation to clear the workspace of an owner or organization default", async () => {
  const path = process.env[configKey]!;
  for (const [scope, key] of [["org example", "example/*"], ["owner example-person", "example-person/*"]]) {
    const route = { channel, workspace: "https://example.slack.com" };
    await writeFile(path, JSON.stringify({ [key]: route }));
    let confirmations = 0;
    await session().setup({
      async formDialog() { return { data: { channel, workspace: "" } }; },
      async confirm() { confirmations++; return false; },
      notify() {},
    }, scope);
    expect(confirmations).toBe(1);
    expect(JSON.parse(await readFile(path, "utf8"))[key]).toEqual(route);
  }
});

test("inherits an organization Markdown share and channel while overriding only the repository re-review template", async () => {
  const config = process.env[configKey]!;
  await mkdir(join(scratch, "templates"));
  await writeFile(join(scratch, "templates", "org-share.md"), "**Company review**\n\n{{pr_url}}\n");
  await writeFile(join(scratch, "templates", "repo-rereview.md"), "Re-review `{{head_sha}}` on {{repo}}.\n");
  await writeFile(config, JSON.stringify({
    "example/*": { channel, templates: { share: { file: "templates/org-share.md" }, request_rereview: "Org re-review" } },
  }));
  const omp = session();
  const notices: string[] = [];
  await omp.setup({
    async formDialog() {
      return { data: { mode: "custom", channel: "", share: "", request_rereview: "file: templates/repo-rereview.md" } };
    },
    async confirm() { throw new Error("A template-only override does not change the channel"); },
    notify(message) { notices.push(message); },
  }, "example/repo");
  expect(notices).toEqual([`Slack route saved for example/repo (${channel}).`]);
  expect(JSON.parse(await readFile(config, "utf8"))["example/repo"]).toEqual({
    templates: { request_rereview: { file: "templates/repo-rereview.md" } },
  });
  const share = (await omp.run("share")).details!;
  expect(share).toMatchObject({ channel, message: `**Company review**\n\n${prUrl}\n` });
  await omp.run("record_delivery", { ticket: share.ticket, channel, ts });
  await writeFile(join(scratch, "templates", "repo-rereview.md"), "    Updated {{head_sha}} on {{repo}}.\n");
  omp.remote.headRefOid = reviewHead;
  expect((await omp.run("request_rereview", { headSha: reviewHead })).details).toMatchObject({
    channel, threadTs: ts, message: `    Updated ${reviewHead} on example/repo.\n`,
  });
});

test("rejects missing and out-of-scope Markdown references without falling back or reserving a delivery", async () => {
  const config = process.env[configKey]!;
  const templates = join(scratch, "templates");
  await mkdir(templates);
  const outside = join(scratch, "outside.md");
  await writeFile(outside, "Content outside the template directory");
  await symlink(outside, join(templates, "linked.md"));
  await mkdir(join(templates, "directory.md"));
  await writeFile(join(templates, "not-markdown.txt"), "Not Markdown");
  const omp = session();
  for (const file of [outside, "outside.md", "templates/../outside.md", "templates/linked.md",
    "templates/missing.md", "templates/directory.md", "templates/not-markdown.txt"]) {
    await writeFile(config, JSON.stringify({
      "example/*": { channel, templates: { share: "Organization fallback" } },
      "example/repo": { templates: { share: { file } } },
    }));
    const failure = await omp.run("share");
    expect(failure.details).toBeUndefined();
    expect(failure.content[0].text).toContain("Invalid Slack template");
  }
  await writeFile(join(templates, "not-markdown.md"), "Now valid: {{pr_url}}");
  await writeFile(config, JSON.stringify({
    "example/*": { channel },
    "example/repo": { templates: { share: { file: "templates/not-markdown.md" } } },
  }));
  expect((await omp.run("share")).details?.message).toBe(`Now valid: ${prUrl}`);
});

test("Ego needs explicit opt-in and a fresh registry without configured or discoverable Slack MCP", async () => {
  const path = process.env[configKey]!;
  const workspace = "https://company.slack.com";
  const omp = session();
  const choice = { transport: "ego" };
  expect((await omp.run("share", choice)).content[0].text).toContain("not enabled");
  await writeFile(path, JSON.stringify({ "example/*": { channel, workspace, egoFallback: true, mcpServer: "internal-chat" } }));
  expect((await omp.run("share", choice)).content[0].text).toContain("Check the MCP registry");
  await omp.registry("No MCP servers", { exitCode: 1 });
  expect((await omp.run("share", choice)).details).toBeUndefined();
  await omp.registry("internal-chat  config  http  disconnected  0 tools  error: authorization failed");
  expect((await omp.run("share", choice)).content[0].text).toContain("A Slack MCP is configured");
  await omp.registry("github  config  http  connected  47 tools");
  omp.mcpTools.push({ mcpServerName: "custom", mcpToolName: "slack_send_message" });
  expect((await omp.run("share", choice)).content[0].text).toContain("A Slack MCP is configured");
  omp.mcpTools.length = 0;
  await writeFile(path, JSON.stringify({
    "example/*": { channel, workspace, egoFallback: true },
    "example/repo": { egoFallback: false },
  }));
  expect((await omp.run("share", choice)).content[0].text).toContain("not enabled");
  await writeFile(path, JSON.stringify({ "example/*": { channel, workspace, egoFallback: true } }));
  expect((await omp.run("share", choice)).details).toMatchObject({
    transport: "ego", channel, workspace, browserUrl: `${workspace}/archives/${channel}`,
  });
});

test("retains the team in a configured Slack web link without inheriting it across workspaces", async () => {
  const path = process.env[configKey]!;
  const workspace = "https://company.slack.com";
  const browserUrl = `https://app.slack.com/client/T0123456789/${channel}`;
  const omp = session();
  await omp.setup({
    formDialog: async () => ({ data: { channel: browserUrl, workspace, egoMode: "on" } }),
    confirm: async () => true,
    notify: () => {},
  }, "org example");
  await omp.registry("No MCP servers\n");

  await writeFile(path, JSON.stringify({
    ...JSON.parse(await readFile(path, "utf8")),
    "example/repo": { workspace: "https://other.slack.com" },
  }));
  expect((await omp.run("share", { transport: "ego" })).details).toMatchObject({
    workspace: "https://other.slack.com", browserUrl: `https://other.slack.com/archives/${channel}`,
  });

  const otherPr = prUrl.replace("/7", "/8");
  omp.remote.url = otherPr;
  const config = JSON.parse(await readFile(path, "utf8"));
  delete config["example/repo"];
  await writeFile(path, JSON.stringify(config));
  expect((await omp.run("share", { prUrl: otherPr, transport: "ego" })).details).toMatchObject({
    workspace, channel, browserUrl,
  });
});

test("a repository web link cannot outlive its workspace binding", async () => {
  const path = process.env[configKey]!;
  const workspace = "https://company.slack.com";
  const otherWorkspace = "https://other.slack.com";
  const browserUrl = `https://app.slack.com/client/T0123456789/${channel}`;
  const omp = session();
  await writeFile(path, JSON.stringify({ "example/*": { channel, workspace, egoFallback: true } }));
  const save = (fields: Record<string, string>) => omp.setup({
    formDialog: async () => ({ data: { mode: "custom", channel: browserUrl, ...fields } }),
    confirm: async () => true,
    notify: () => {},
  }, "example/repo");
  await save({});
  await omp.registry("No MCP servers\n");
  expect((await omp.run("share", { transport: "ego" })).details).toMatchObject({
    workspace, browserUrl,
  });

  const config = JSON.parse(await readFile(path, "utf8"));
  config["example/*"].workspace = otherWorkspace;
  await writeFile(path, JSON.stringify(config));
  const otherPr = prUrl.replace("/7", "/8");
  omp.remote.url = otherPr;
  expect((await omp.run("share", { prUrl: otherPr, transport: "ego" })).details).toMatchObject({
    workspace: otherWorkspace, browserUrl: `${otherWorkspace}/archives/${channel}`,
  });

  config["example/*"].workspace = workspace;
  await writeFile(path, JSON.stringify(config));
  await save({ workspace: otherWorkspace });
  const thirdPr = prUrl.replace("/7", "/9");
  omp.remote.url = thirdPr;
  expect((await omp.run("share", { prUrl: thirdPr, transport: "ego" })).details).toMatchObject({
    workspace: otherWorkspace, browserUrl: `${otherWorkspace}/archives/${channel}`,
  });
});

test("browser re-review opens the configured web channel without changing the recorded parent", async () => {
  const workspace = "https://company.slack.com";
  const browserUrl = `https://app.slack.com/client/T0123456789/${channel}`;
  const omp = session();
  await omp.setup({
    formDialog: async () => ({ data: { channel: browserUrl, workspace, egoMode: "on" } }),
    confirm: async () => true,
    notify: () => {},
  }, "org example");
  await omp.registry("No MCP servers\n");
  const share = (await omp.run("share", { transport: "ego" })).details!;
  const parent = `${workspace}/archives/${channel}/p1735000000100001`;
  await omp.run("record_delivery", { ticket: share.ticket, permalink: parent });

  omp.remote.headRefOid = reviewHead;
  const rereview = (await omp.run("request_rereview", { transport: "ego", headSha: reviewHead })).details!;
  expect(rereview).toMatchObject({ workspace, channel, threadTs: ts, browserUrl });
  const reply = `${workspace}/archives/${channel}/p1735000000100002`;
  expect((await omp.run("record_delivery", { ticket: rereview.ticket, permalink: reply })).content[0].text).toContain("does not match");
  expect((await omp.run("record_delivery", { ticket: rereview.ticket, permalink: `${reply}?thread_ts=${ts}&cid=${channel}` })).content[0].text).toContain("recorded");
});

test("browser receipts must match the opted-in workspace, channel and parent message", async () => {
  const path = process.env[configKey]!;
  const workspace = "https://company.slack.com";
  await writeFile(path, JSON.stringify({ "example/*": { channel, workspace, egoFallback: true } }));
  const omp = session();
  await omp.registry("No MCP servers\n");
  const share = (await omp.run("share", { transport: "ego" })).details!;
  const postedPath = `/archives/${channel}/p1735000000100001`;
  expect((await omp.run("record_delivery", { ticket: share.ticket, permalink: `https://other.slack.com${postedPath}` })).content[0].text).toContain("does not match");
  expect((await omp.run("record_delivery", { ticket: share.ticket, permalink: `${workspace}/archives/C999/p1735000000100001` })).content[0].text).toContain("does not match");
  expect((await omp.run("record_delivery", { ticket: share.ticket, permalink: `${workspace}${postedPath}` })).content[0].text).toContain("recorded");
  omp.remote.headRefOid = reviewHead;
  await writeFile(path, JSON.stringify({ "example/*": { channel, workspace: "https://other.slack.com", egoFallback: true } }));
  expect((await omp.run("request_rereview", { headSha: reviewHead, transport: "ego" })).content[0].text).toContain("No recorded Slack thread");
  await writeFile(path, JSON.stringify({ "example/*": { channel, workspace, egoFallback: true } }));
  const reply = (await omp.run("request_rereview", { headSha: reviewHead, transport: "ego" })).details!;
  expect(reply).toMatchObject({ threadTs: ts, browserUrl: `${workspace}${postedPath}` });
  const replyPath = `${workspace}/archives/${channel}/p1735000000100002`;
  expect((await omp.run("record_delivery", { ticket: reply.ticket, permalink: `${replyPath}?thread_ts=1735000000.999999` })).content[0].text).toContain("does not match");
  expect((await omp.run("record_delivery", { ticket: reply.ticket, permalink: `${replyPath}?thread_ts=${ts}&cid=${channel}` })).content[0].text).toContain("recorded");
});

test("workspace-bound MCP receipts are verified and a released MCP delivery cannot switch to Ego", async () => {
  const workspace = "https://company.slack.com";
  await writeFile(process.env[configKey]!, JSON.stringify({ "example/*": { channel, workspace, egoFallback: true } }));
  const omp = session();
  const share = (await omp.run("share")).details!;
  expect(share).toMatchObject({ workspace, transport: "mcp" });
  expect((await omp.run("record_delivery", { ticket: share.ticket, channel, ts, workspace: "https://other.slack.com" })).content[0].text).toContain("does not match");
  expect((await omp.run("record_delivery", { ticket: share.ticket, channel, ts })).content[0].text).toContain("does not match");
  await omp.run("release_unsent", { ticket: share.ticket });
  await omp.registry("No MCP servers");
  expect((await omp.run("share", { transport: "ego" })).content[0].text).toContain("already selected a different transport");
  const retry = (await omp.run("share", { transport: "mcp" })).details!;
  expect((await omp.run("record_delivery", { ticket: retry.ticket, channel, ts, workspace })).content[0].text).toContain("recorded");
  omp.remote.headRefOid = reviewHead;
  expect((await omp.run("request_rereview", { headSha: reviewHead, transport: "ego" })).details?.threadTs).toBe(ts);
});

test("a personal owner route infers the workspace from the pasted channel link and requires confirmation", async () => {
  const workspace = "https://company.slack.com";
  const omp = session();
  const notices: string[] = [];
  await omp.setup({
    async formDialog(html) {
      expect(html).toContain("example-person/*");
      return { data: { channel: `${workspace}/archives/${channel}`, egoMode: "on" } };
    },
    async confirm() { return true; },
    notify(message) { notices.push(message); },
  }, "owner example-person");
  expect(notices).toEqual([`Slack route saved for example-person/* (${channel}).`]);
  const routes = JSON.parse(await readFile(process.env[configKey]!, "utf8"));
  expect(routes["example-person/*"]).toEqual({ channel, workspace, egoFallback: true, templates: {} });
});

test("selects mentions per action, with repo defaults ahead of owner overrides and explicit empty lists", async () => {
  const human = "U0123456789";
  const bot = "U9876543210";
  const ownerReviewer = "W0123456789";
  const templates = { share: "{{mentions}}\nShare", request_rereview: "{{mentions}}\nRe-review" };
  const config = process.env[configKey]!;
  const org = { channel, mentions: [ownerReviewer], rereviewMentions: [ownerReviewer, bot], templates };
  await writeFile(config, JSON.stringify({
    "example/*": org,
    "example/repo": { mentions: [human], shareMentions: [] },
  }));
  const omp = session();
  const opening = (await omp.run("share")).details!;
  expect(opening.message).toBe("Share");
  await omp.run("record_delivery", { ticket: opening.ticket, channel, ts });
  const otherUrl = prUrl.replace(/\/7$/, "/8");
  const other = session();
  other.remote.url = otherUrl;
  await writeFile(config, JSON.stringify({
    "example/*": org,
    "example/repo": { mentions: [human], shareMentions: [ownerReviewer] },
  }));
  expect((await other.run("share", { prUrl: otherUrl })).details?.message).toBe(`<@${ownerReviewer}>\nShare`);
  await writeFile(config, JSON.stringify({
    "example/*": org,
    "example/repo": { mentions: [human], shareMentions: [] },
  }));
  omp.remote.headRefOid = reviewHead;
  const rereview = { headSha: reviewHead };
  expect((await omp.run("request_rereview", rereview)).details?.message).toBe(`<@${human}>\nRe-review`);

  await writeFile(config, JSON.stringify({ "example/*": org, "example/repo": {
    mentions: [human], rereviewMentions: [human, bot],
  } }));
  expect((await omp.run("request_rereview", rereview)).details?.message).toBe(`<@${human}> <@${bot}>\nRe-review`);

  await writeFile(config, JSON.stringify({ "example/*": org }));
  expect((await omp.run("request_rereview", rereview)).details?.message).toBe(`<@${ownerReviewer}> <@${bot}>\nRe-review`);
  await writeFile(config, JSON.stringify({ "example/*": { ...org, rereviewMentions: ["@Usagi"] } }));
  expect((await omp.run("request_rereview", rereview)).content[0].text).toContain("No Slack route");
});

test("renders configured Slack members and summary with a designated Jira link before PR or branch candidates", async () => {
  const omp = session();
  const site = "https://team.atlassian.net";
  await writeFile(process.env[configKey]!, JSON.stringify({
    "example/*": { channel, jiraBaseUrl: site, mentions: ["U0123456789"], templates: {
      share: "{{mentions}}\n{{description}}\n{{pr_url}}\n{{jira_url}}",
    } },
  }));
  omp.remote.body = `${site}/browse/API-12`;
  omp.remote.headRefName = "feature/API-13";
  for (const params of [{}, { description: "a\nb\nc" }, { description: "<@U0123456789>" },
    { description: "summary", jiraUrl: "https://other.atlassian.net/browse/API-1" }]) {
    expect((await omp.run("share", { ...params })).details).toBeUndefined();
  }
  const description = "NFT 목록 API가 Standard를 반환합니다.\n개별 조회를 제거했습니다.";
  const jiraUrl = `${site}/browse/API-11`;
  expect((await omp.run("share", { description, jiraUrl })).details?.message)
    .toBe(`<@U0123456789>\n${description}\n${prUrl}\n${jiraUrl}`);
});

test("Jira resolution uses a unique body link or a branch key on a known site, never guessing between tickets", async () => {
  const site = "https://team.atlassian.net";
  const ticket = `${site}/browse/API-12`;
  for (const [index, [body, headRefName, base, expected]] of [
    [`[task](${ticket})`, "feature/API-13", site, ticket],
    ["", "feature/API-12-fix", site, ticket],
    ["", "feature/API-12", undefined, ""],
    ["", "feature/API-12-API-13", site, ""],
    [`${ticket} ${site}/browse/API-13`, "feature/API-12", site, ""],
    [ticket, "", undefined, ticket],
  ].entries()) {
    const omp = session();
    const url = `https://github.com/example/repo/pull/${index + 1}`;
    Object.assign(omp.remote, { url, body, headRefName });
    await writeFile(process.env[configKey]!, JSON.stringify({
      "example/*": { channel, jiraBaseUrl: base, mentions: ["U0123456789"], templates: { share: "{{mentions}}\n{{jira_url}}\n{{pr_url}}" } },
      "example/repo": { mentions: [] },
    }));
    expect((await omp.run("share", { prUrl: url })).details?.message).toBe(expected ? `${expected}\n${url}` : url);
  }
});
