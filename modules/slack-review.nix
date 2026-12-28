{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.workstation.slackReview;
  user = config.system.primaryUser;
  home = config.users.users.${user}.home;
  dataDir = "${home}/.local/share/omp-slack-review";
  connector = pkgs.callPackage ../packages/slack-agent-connector.nix { };
  omp = lib.getExe config.workstation.omp.package;
  settings = (pkgs.formats.yaml { }).generate "omp-slack-review.yaml" {
    github = {
      enabled = true;
      cache.enabled = false;
    };
    fetch.enabled = false;
    tools.restrictedFolders = [ "/" ];
    retry.modelFallback = false;
  };
  worker = pkgs.writeShellApplication {
    # The connector's native adapter resolves `omp` on PATH.
    name = "omp";
    inheritPath = false;
    runtimeInputs = [ pkgs.gh ];
    text = ''
      export PATH="$PATH:/usr/bin:/bin"
      export GH_CONFIG_DIR="$HOME/.config/omp-slack-review/gh"
      model_file="$HOME/.config/omp-slack-review/model"
      if [[ ! -r "$model_file" ]]; then
        printf 'Set the approved provider/model in %s\n' "$model_file" >&2
        exit 1
      fi
      model=$(<"$model_file")
      if [[ ! "$model" =~ ^[A-Za-z0-9._-]+/[^[:space:]]+$ ]]; then
        printf 'Expected provider/model in %s\n' "$model_file" >&2
        exit 1
      fi
      exec ${omp} "$@" --profile slack-review --model "$model" \
        --cwd "$HOME/.local/share/omp-slack-review" --config ${settings} \
        --no-tools --tools read,github --approval-mode always-ask \
        --offline --no-skills --no-rules --no-context-files \
        --append-system-prompt ${../scripts/slack-review/review-prompt.md}
    '';
  };
  publishGh = pkgs.writeShellApplication {
    name = "slack-review-publish-gh";
    text = ''
      unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN GH_DEBUG
      export GH_CONFIG_DIR="$HOME/.config/omp-slack-review/publish-gh"
      export GH_PROMPT_DISABLED=1
      exec ${lib.getExe pkgs.gh} "$@"
    '';
  };
  setup = pkgs.writeShellApplication {
    name = "omp-slack-review";
    text = ''
      export SLACK_AGENT_DATA="$HOME/.local/share/omp-slack-review"
      exec ${omp} --profile slack-review --no-skills --no-rules --no-context-files \
        --trusted-extension ${connector}/lib/node_modules/slack-agent-connector/extensions/omp.js
    '';
  };
in
{
  options.workstation.slackReview.enable = lib.mkEnableOption "the local Slack to OMP review receiver";

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = config.workstation.omp.enable;
        message = "Slack review requires workstation.omp.enable.";
      }
    ];

    home-manager.users.${user}.home.file.".local/bin/omp-slack-review".source = lib.getExe setup;

    launchd.user.agents.omp-slack-review.serviceConfig = {
      Label = "com.nix-workstation.omp-slack-review";
      ProgramArguments = [
        (lib.getExe connector)
        "serve"
        "--data"
        dataDir
        "--host"
        "127.0.0.1"
        "--port"
        "4037"
      ];
      EnvironmentVariables = {
        HOME = home;
        PATH = "${worker}/bin:/usr/bin:/bin";
        SLACK_REVIEW_PUBLISH_CONFIG = "${home}/.config/omp-slack-review/config.json";
        SLACK_REVIEW_GH = lib.getExe publishGh;
        SLACK_REVIEW_RECEIVE_ONLY = "1";
      };
      Umask = 63; # 077 octal: keep receiver state and logs private.
      RunAtLoad = true;
      KeepAlive = true;
      ThrottleInterval = 30;
      StandardOutPath = "${home}/Library/Logs/omp-slack-review.log";
      StandardErrorPath = "${home}/Library/Logs/omp-slack-review.error.log";
    };
  };
}
