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
      --replace-fail 'return verifyAdapterReply({ ...reply, session_id: sessionId || undefined });' \
        'return { ...verifyAdapterReply({ ...reply, session_id: sessionId || undefined }), reviews: adapter.type === "omp" ? reply.reviews : undefined };'
    substituteInPlace src/engine.mjs \
      --replace-fail "import { dispatch } from './adapters.mjs';" \
        "import { dispatch, runProcess } from './adapters.mjs'; import { handlePublication } from './publish.mjs';" \
      --replace-fail '      this.acceptReply(job, result);' \
        '      if (agent.adapter.type === "omp") {
        const current = () => !signal.aborted && this.store.current(job);
        const statuses = await handlePublication(result.reviews, envelope, runProcess, signal, current);
        if (!current()) return;
        if (statuses.length) {
          const status = "GitHub: " + statuses.join("\n");
          const combined = [result.reply, status].filter(Boolean).join("\n\n");
          result.reply = combined.length <= 12000 ? combined : status.slice(0, 12000);
        }
      }
      this.acceptReply(job, result);'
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
