{ inputs, ... }:

let
  user = {
    username = "junghoon";
    homeDirectory = "/Users/junghoon";
  };
in
{
  imports = [
    ../modules/darwin.nix
    ../modules/ego.nix
    ../modules/languages
    ../modules/omp.nix
    ../modules/mcp/gnomcp.nix
    ../modules/maintenance.nix
    ../modules/worktree-report.nix
    ../modules/paseo.nix
  ];

  nixpkgs.hostPlatform = "aarch64-darwin";
  nix.enable = false;

  security.pam.services.sudo_local.touchIdAuth = true;

  workstation = {
    ego.enable = true;
    omp.enable = true;
    mcp.gnomcp.enable = true;
    maintenance = {
      enable = true;
      mole.enable = true;
      dockerPrune.enable = true;
      nixGc.enable = true;
    };
  };

  users.users.${user.username}.home = user.homeDirectory;

  nix-homebrew = {
    enable = true;
    enableRosetta = false;
    autoMigrate = true;
    user = user.username;
    mutableTaps = true;
    taps = {
      "homebrew/homebrew-core" = inputs.homebrew-core;
      "homebrew/homebrew-cask" = inputs.homebrew-cask;
      "hashicorp/tap" = inputs.hashicorp-tap;
    };
  };

  home-manager = {
    useGlobalPkgs = true;
    useUserPackages = true;
    extraSpecialArgs = {
      inherit inputs;
      workstationUser = user;
    };
    users.${user.username} = import ../modules/home-manager.nix;
  };

  system = {
    primaryUser = user.username;
    configurationRevision = inputs.self.rev or inputs.self.dirtyRev or null;
    stateVersion = 6;
  };
}
