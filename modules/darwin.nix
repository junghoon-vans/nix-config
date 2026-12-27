{
  config,
  lib,
  pkgs,
  ...
}:

let
  userHome = config.users.users.${config.system.primaryUser}.home;
  appStoreIDs = map toString (builtins.attrValues config.homebrew.masApps);
  logiOptions = (builtins.fromJSON (builtins.readFile ../release-pins.json)).logi-options-plus;
  logiOptionsArchive = pkgs.fetchurl {
    name = "logi-options-plus-offline.zip";
    url = "https://download01.logi.com/web/ftp/pub/techsupport/optionsplus/logioptionsplus_installer_offline.zip?versionId=${logiOptions.archiveVersion}";
    inherit (logiOptions) hash;
  };
  homeManagerBackup = pkgs.writeShellScript "home-manager-backup" ''
    target="$1"
    backup="''${target}.pre-nix.$(${pkgs.coreutils}/bin/date -u +%Y%m%dT%H%M%S.%NZ)"
    ${pkgs.coreutils}/bin/mv -- "$target" "$backup"
  '';
in

{
  nixpkgs.config.allowUnfreePredicate = pkg: builtins.elem (lib.getName pkg) [ "openmarket" ];

  environment.systemPackages = [
    (pkgs.callPackage ../packages/apm.nix { })
    (pkgs.callPackage ../packages/agent-desktop.nix { })
    (pkgs.callPackage ../packages/paseo.nix { })
    (pkgs.callPackage ../packages/tern.nix { })
    (pkgs.callPackage ../packages/openmarket.nix { })
    (pkgs.callPackage ../packages/kiri.nix { })
    (pkgs.callPackage ../packages/sem.nix { })
    pkgs.gws
    pkgs.worktrunk
  ];
  home-manager.backupCommand = homeManagerBackup;

  homebrew = {
    enable = true;
    taps = builtins.attrNames config.nix-homebrew.taps ++ [ "fif7y/tap" ];
    greedyCasks = true;
    onActivation = {
      autoUpdate = false;
      upgrade = false;
      cleanup = "none";
      # App Store installs run as root below, not through user-owned brew.
      extraEnv.HOMEBREW_BUNDLE_MAS_SKIP = lib.concatStringsSep " " appStoreIDs;
    };

    brews = [
      "neovim"
      "mole"
      "hugo"
      "git"
      "git-delta"
      "gh"
      "lazygit"
      "act"
      "actionlint"
      "prek"
      "delve"
      "go-task"
      "tmux"
      "cmake"
      "pkgconf"
      "shellcheck"
      "shfmt"
      "yamlfmt"
      "awscli"
      "kubernetes-cli"
      "helm"
      "hashicorp/tap/terraform"
      "grpcurl"
      "mysql-client"
      "libpq"
      "bat"
      "eza"
      "ripgrep"
      "ast-grep"
      "fd"
      "htop"
      "jq"
      "tlrc"
      "fzf"
      "zoxide"
    ];

    casks = [
      "brave-browser"
      "chatgpt"
      "session-manager-plugin"
      "tailscale-app"
      "karabiner-elements"
      "fif7y/tap/dimble" # Requires macOS 27 or later.
      "hop"
      "headlamp"
      "zed"
      "datagrip"
      "discord"
      "notion"
      "obsidian"
      "slack"
      "telegram"
      "displaylink"
      "font-fira-code-nerd-font"
      "font-d2coding"
    ];

    masApps = {
      KakaoTalk = 869223134;
    };
  };

  system = {
    activationScripts = {
      homebrew.text = lib.mkBefore (
        lib.optionalString (appStoreIDs != [ ]) ''
          # Activation clears sudo's environment; mas 7 needs the App Store user's IDs.
          SUDO_UID="$(/usr/bin/id -u ${lib.escapeShellArg config.system.primaryUser})" \
          SUDO_GID="$(/usr/bin/id -g ${lib.escapeShellArg config.system.primaryUser})" \
            ${pkgs.mas}/bin/mas install ${lib.escapeShellArgs appStoreIDs}
        ''
      );

      defaults.text = lib.mkBefore ''
        sudo --user=${config.system.primaryUser} --set-home mkdir -p \
          "${userHome}/Library/Application Support/DockStacks/Development" \
          "${userHome}/Library/Application Support/DockStacks/Workspace"
      '';

      extraActivation.text = ''
        ${pkgs.bash}/bin/bash ${../scripts/nix/install-logi-options-plus.sh} \
          ${logiOptionsArchive} ${lib.escapeShellArg logiOptions.version} \
          ${lib.escapeShellArg "${config.homebrew.prefix}/bin/brew"} \
          ${lib.escapeShellArg config.system.primaryUser}

        if sudo --user=${config.system.primaryUser} --set-home \
          ${config.homebrew.prefix}/bin/brew list --cask paseo >/dev/null 2>&1; then
          sudo --user=${config.system.primaryUser} --set-home \
            ${config.homebrew.prefix}/bin/brew uninstall --cask paseo
        fi
      '';
    };

    defaults = {
      NSGlobalDomain = {
        AppleInterfaceStyle = "Dark";
        AppleShowAllExtensions = true;
        InitialKeyRepeat = 15;
        KeyRepeat = 2;
        NSAutomaticCapitalizationEnabled = false;
        NSAutomaticDashSubstitutionEnabled = false;
        NSAutomaticPeriodSubstitutionEnabled = false;
        NSAutomaticQuoteSubstitutionEnabled = false;
        NSAutomaticSpellingCorrectionEnabled = false;
        NSDocumentSaveNewDocumentsToCloud = false;
      };
      dock = {
        autohide = true;
        autohide-delay = 0.0;
        autohide-time-modifier = 0.4;
        launchanim = false;
        show-recents = false;
        persistent-apps = [
          "/Applications/Nix Apps/Paseo.app"
          "/Applications/Zed.app"
          "/Applications/Slack.app"
          "/Applications/KakaoTalk.app"
        ];
        persistent-others = [
          {
            folder = {
              path = "${userHome}/Library/Application Support/DockStacks/Development";
              arrangement = "name";
              displayas = "folder";
              showas = "grid";
            };
          }
          {
            folder = {
              path = "${userHome}/Library/Application Support/DockStacks/Workspace";
              arrangement = "name";
              displayas = "folder";
              showas = "grid";
            };
          }
          {
            folder = {
              path = "${userHome}/Downloads";
              arrangement = "date-added";
              displayas = "stack";
              showas = "fan";
            };
          }
        ];
      };
      finder = {
        AppleShowAllFiles = true;
        FXDefaultSearchScope = "SCcf";
        FXEnableExtensionChangeWarning = false;
        ShowPathbar = true;
        ShowStatusBar = true;
        _FXSortFoldersFirst = true;
      };
      screencapture = {
        disable-shadow = true;
        location = "${userHome}/Pictures/Screenshots";
      };
    };
  };
}
