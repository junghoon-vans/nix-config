{
  lib,
  buildNpmPackage,
  fetchFromGitHub,
  nodejs_24,
}:

let
  pin = (builtins.fromJSON (builtins.readFile ../release-pins.json)).slack-agent-connector;
in
buildNpmPackage {
  pname = "slack-agent-connector";
  inherit (pin) version npmDepsHash;
  nodejs = nodejs_24;
  src = fetchFromGitHub {
    owner = "awpsec";
    repo = "slack-agent-connector";
    inherit (pin) rev hash;
  };
  dontNpmBuild = true;
  npmFlags = [ "--ignore-scripts" ];

  postPatch = ''
    # LaunchAgent is the sole owner of the receiver. Never auto-spawn it from OMP.
    substituteInPlace src/extension-tools.mjs \
      --replace-fail 'connect(directory);' 'connect(directory, { autoStart: false });'
    substituteInPlace bin/slack-agent.mjs \
      --replace-fail 'ensureDaemon(directory),' 'ensureDaemon(directory, { autoStart: false }),' \
      --replace-fail '\nSettings: ''${app.settingsUrl()}' ""
    # The reverse proxy serves only Slack events. Admin tickets stay on loopback.
    substituteInPlace src/server.mjs \
      --replace-fail 'const settingsUrl = () => `''${base()}' 'const settingsUrl = () => `''${localBase}'
    # Handle publication between model output and the connector's Slack reply.
    cp ${../scripts/slack-review/publish.mjs} src/publish.mjs
    substituteInPlace src/adapters.mjs \
      --replace-fail 'Return a JSON object with one field, "reply": a Slack message string, or null to stay silent.' \
        'Return a JSON object with "reply": a Slack message string or null to stay silent, and any additional fields specified by the reviewer policy.' \
      --replace-fail 'slack: envelope.slack, context: envelope.context })' \
        'slack: envelope.slack, context: envelope.context, publication: envelope.publication })' \
      --replace-fail 'return verifyAdapterReply({ ...reply, session_id: sessionId || undefined });' \
        'return { ...verifyAdapterReply({ ...reply, session_id: sessionId || undefined }), reviews: adapter.type === "omp" ? reply.reviews : undefined };'
    substituteInPlace src/engine.mjs \
      --replace-fail "import { dispatch } from './adapters.mjs';" \
        "import { dispatch, runProcess } from './adapters.mjs'; import { handlePublication, publicationContext } from './publish.mjs';" \
      --replace-fail '      const result = await this.dispatchRun(agent.adapter, envelope, { signal });' \
        '      if (agent.adapter.type === "omp") envelope.publication = await publicationContext(envelope, runProcess, signal);
      if (!this.store.current(job) || signal.aborted) return;
      const result = await this.dispatchRun(agent.adapter, envelope, { signal });' \
      --replace-fail '      this.acceptReply(job, result);' \
        '      if (agent.adapter.type === "omp") {
        const current = () => !signal.aborted && this.store.current(job);
        const statuses = await handlePublication(result.reviews, envelope, runProcess, signal, current);
        if (!current()) return;
        for (const status of statuses) console.log(JSON.stringify({ delivery: job.id, review: status }));
      }
      this.acceptReply(job, result);' \
      --replace-fail '    const result = verifyAdapterReply(creating ? { ...raw, reply: null } : raw);' \
        '    const receiveOnly = process.env.SLACK_REVIEW_RECEIVE_ONLY === "1";
    const result = verifyAdapterReply(creating || receiveOnly ? { ...raw, reply: null } : raw);' \
      --replace-fail 'const reaction = !creating && !result.reply' \
        'const reaction = !receiveOnly && !creating && !result.reply' \
      --replace-fail '    const event = JSON.parse(job.event), { token } = this.store.get' \
        '    if (process.env.SLACK_REVIEW_RECEIVE_ONLY === "1") {
      this.store.updateJob(job.id, { status: "skipped", error: "", reply: null, reaction: null });
      return;
    }
    const event = JSON.parse(job.event), { token } = this.store.get'
    substituteInPlace src/slack.mjs \
      --replace-fail '({ user: m.user || m.bot_id ||' '({ automated: Boolean(m.bot_id || m.app_id || m.subtype === "bot_message"), user: m.user || m.bot_id ||'
  '';

  meta = {
    description = "Slack Events API connector with an OMP extension and native session adapter";
    homepage = "https://github.com/awpsec/slack-agent-connector";
    license = lib.licenses.mit;
    mainProgram = "slack-agent";
  };
}
