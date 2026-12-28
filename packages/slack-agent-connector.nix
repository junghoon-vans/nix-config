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
  '';

  meta = {
    description = "Slack Events API connector with an OMP extension and native session adapter";
    homepage = "https://github.com/awpsec/slack-agent-connector";
    license = lib.licenses.mit;
    mainProgram = "slack-agent";
  };
}
