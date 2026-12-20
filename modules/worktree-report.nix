{
  config,
  lib,
  pkgs,
  ...
}:

let
  user = config.system.primaryUser;
  userHome = config.users.users.${user}.home;
in
{
  config = lib.mkIf config.workstation.maintenance.enable {
    launchd.agents.weekly-worktree-report.serviceConfig = {
      Label = "com.nix-workstation.weekly-worktree-report";
      ProgramArguments = [
        "${pkgs.python3}/bin/python3"
        "-B"
        "${../scripts/maintenance/worktree-report.py}"
      ];
      EnvironmentVariables = {
        HOME = userHome;
        PATH = "/run/current-system/sw/bin:/etc/profiles/per-user/${user}/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin";
      };
      StartCalendarInterval = {
        Weekday = 1;
        Hour = 11;
        Minute = 0;
      };
      StandardOutPath = "${userHome}/Library/Logs/worktree-report.log";
      StandardErrorPath = "${userHome}/Library/Logs/worktree-report.error.log";
      ProcessType = "Background";
    };
  };
}
