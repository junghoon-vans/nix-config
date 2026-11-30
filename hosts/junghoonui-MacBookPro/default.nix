{
  config,
  lib,
  pkgs,
  ...
}:

let
  user = config.system.primaryUser;
  home = config.users.users.${user}.home;
  paseo = pkgs.callPackage ../../packages/paseo.nix { };
in

{
  imports = [
    ../common.nix
    ../../modules/hermes.nix
  ];

  workstation.hermes.enable = true;

  # Disable Desktop's built-in daemon management before enabling this job for the same home.
  launchd.user.agents.paseo.serviceConfig = {
    Label = "com.nix-workstation.paseo";
    ProgramArguments = [
      (lib.getExe' paseo "paseo")
      "daemon"
      "run"
    ];
    EnvironmentVariables = {
      HOME = home;
      PASEO_HOME = "${home}/.paseo";
      SHELL = "/bin/zsh";
      PATH = lib.concatStringsSep ":" [
        "/run/current-system/sw/bin"
        "/etc/profiles/per-user/${user}/bin"
        "${home}/.local/bin"
        "${home}/.local/share/mise/shims"
        "/nix/var/nix/profiles/default/bin"
        "/opt/homebrew/bin"
        "/usr/local/bin"
        "/usr/bin"
        "/bin"
        "/usr/sbin"
        "/sbin"
      ];
    };
    RunAtLoad = true;
    KeepAlive = true;
    ThrottleInterval = 30;
    WorkingDirectory = home;
    StandardOutPath = "${home}/Library/Logs/paseo-launchd.log";
    StandardErrorPath = "${home}/Library/Logs/paseo-launchd.error.log";
  };

  workstation.languages = {
    gno.enable = true;
    go.enable = true;
    node.enable = true;
    typescript.enable = true;
    python.enable = true;
    rust.enable = true;
    bun.enable = true;
    xml.enable = true;
  };
}
