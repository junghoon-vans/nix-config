{
  inputs,
  lib,
  pkgs,
  workstationUser,
  ...
}:

let
  inherit (workstationUser) username homeDirectory;
  apm = pkgs.callPackage ../packages/apm.nix { };
  apmInputs = pkgs.runCommand "nix-config-apm-inputs" { } ''
    mkdir -p "$out"
    cp ${../apm.yml} "$out/apm.yml"
    cp ${../apm.lock.yaml} "$out/apm.lock.yaml"
    cp -R ${../skills} "$out/skills"
  '';
  paseoPlugins = builtins.fromJSON (builtins.readFile ./paseo-plugins.json);
  paseoPluginConfig = lib.mapAttrs (
    name: plugin:
    let
      source =
        assert plugin.source == "github";
        pkgs.fetchzip {
          url = "https://github.com/${plugin.repository}/archive/${plugin.revision}.tar.gz";
          inherit (plugin) hash;
        };
      package =
        if name == "paseo-exporter" then
          pkgs.callPackage ../packages/paseo-exporter.nix { inherit source; }
        else
          source;
    in
    {
      source = "directory";
      path = "${package}" + lib.optionalString (plugin.directory != "") "/${plugin.directory}";
      inherit (plugin) enabled;
    }
  ) paseoPlugins;
  paseoConfig = builtins.fromJSON (builtins.readFile ../home/.paseo/config.json);
  ohMyZsh = pkgs.runCommand "oh-my-zsh" { } ''
    cp -a ${inputs.oh-my-zsh}/. "$out"
    chmod -R u+w "$out/custom"

    rm -rf \
      "$out/custom/plugins/zsh-autosuggestions" \
      "$out/custom/plugins/zsh-completions" \
      "$out/custom/plugins/zsh-hangul" \
      "$out/custom/plugins/zsh-syntax-highlighting" \
      "$out/custom/themes/spaceship-prompt" \
      "$out/custom/themes/spaceship.zsh-theme"

    ln -s ${inputs.zsh-autosuggestions} "$out/custom/plugins/zsh-autosuggestions"
    ln -s ${inputs.zsh-completions} "$out/custom/plugins/zsh-completions"
    ln -s ${inputs.zsh-hangul} "$out/custom/plugins/zsh-hangul"
    ln -s ${inputs.zsh-syntax-highlighting} "$out/custom/plugins/zsh-syntax-highlighting"
    ln -s ${inputs.spaceship-prompt} "$out/custom/themes/spaceship-prompt"
    ln -s ${inputs.spaceship-prompt}/spaceship.zsh-theme "$out/custom/themes/spaceship.zsh-theme"
  '';
  dockStackRoot = "Library/Application Support/DockStacks";
  dockStackAliases = {
    "${dockStackRoot}/Development/DataGrip.app" = "/Applications/DataGrip.app";
    "${dockStackRoot}/Development/Headlamp.app" = "/Applications/Headlamp.app";
    "${dockStackRoot}/Development/Kiri.app" = "/Applications/Nix Apps/Kiri.app";
    "${dockStackRoot}/Development/Zed.app" = "/Applications/Zed.app";
    "${dockStackRoot}/Workspace/ChatGPT.app" = "/Applications/ChatGPT.app";
    "${dockStackRoot}/Workspace/Discord.app" = "/Applications/Discord.app";
    "${dockStackRoot}/Workspace/Notion.app" = "/Applications/Notion.app";
    "${dockStackRoot}/Workspace/Obsidian.app" = "/Applications/Obsidian.app";
    "${dockStackRoot}/Workspace/Telegram.app" = "/Applications/Telegram.app";
  };
  retiredDockStackAliases = {
    "${dockStackRoot}/Development/Terminal.app" = "/System/Applications/Utilities/Terminal.app";
  };
  # Keep upstream's LSP registration; reuse Zed's built-in Go grammar.
  zedGnoManifest = (pkgs.formats.toml { }).generate "extension.toml" (
    removeAttrs (builtins.fromTOML (builtins.readFile "${inputs.zed-gno}/extension.toml")) [
      "grammars"
    ]
    // {
      lib = {
        kind = "Rust";
        version = "0.7.0";
      };
    }
  );
  zedGno = pkgs.pkgsCross.wasm32-wasip1.rustPlatform.buildRustPackage {
    pname = "zed-gno-extension";
    version = "0.1.0";
    src = inputs.zed-gno;
    cargoLock.lockFile = "${inputs.zed-gno}/Cargo.lock";
    nativeBuildInputs = [
      pkgs.pkgsCross.wasm32-wasip1.lld
      pkgs.wasm-tools
    ];
    env.RUSTFLAGS = "-C linker=wasm-ld";
    # Zed loads a WASI component, not the core module produced by wasip1.
    wasiAdapter = pkgs.fetchurl {
      url = "https://github.com/bytecodealliance/wasmtime/releases/download/v30.0.2/wasi_snapshot_preview1.reactor.wasm";
      hash = "sha256-BYocDKOrsq4B8f4wNbkACMksPvJCFP1HkGRjx5/GpYs=";
    };
    extensionManifest = zedGnoManifest;
    installPhase = builtins.readFile ../scripts/zed/install-gno-extension.sh;
    doCheck = false; # The cross-compiled library cannot run on the build host.
  };
in
{
  imports = [ ./tern-plugins.nix ];

  home = {
    inherit username homeDirectory;
    stateVersion = "26.05";
    packages = [ pkgs.mise ];
    sessionPath = [ "$HOME/.local/bin" ];
  };

  home.file = {
    ".zshrc".source = ../home/.zshrc;
    ".gitconfig".source = ../home/.gitconfig;
    ".gitignore_global".source = ../home/.gitignore_global;
    ".paseo/config.json".text = builtins.toJSON (
      paseoConfig
      // {
        pluginsEnabled = true;
        plugins = (paseoConfig.plugins or { }) // paseoPluginConfig;
        daemon = paseoConfig.daemon // {
          agentProfiles = map (
            profile:
            if profile.id == "agent_profile_omp_poteto" then
              profile
              // {
                systemPrompt = "${homeDirectory}/.local/share/nix-config/skills/poteto-mode/SKILL.md";
              }
            else
              profile
          ) paseoConfig.daemon.agentProfiles;
        };
      }
    );
    ".omp/agent/lsp.yml".source = ../home/.omp/agent/lsp.yml;
    ".omp/agent/RULES.md".source = ../home/.omp/agent/RULES.md;
    ".omp/agent/agents/frontend.md".source = ../home/.omp/agent/agents/frontend.md;
    ".omp/agent/agents/frontend-deep.md".source = ../home/.omp/agent/agents/frontend-deep.md;
    ".config/gh/config.yml".source = ../home/.config/gh/config.yml;
    ".config/terminal/com.apple.Terminal.plist".source =
      ../home/.config/terminal/com.apple.Terminal.plist;
    ".config/nvim/init.lua".source = ../home/.config/nvim/init.lua;
    ".config/nvim/lua/config/lazy.lua".source = ../home/.config/nvim/lua/config/lazy.lua;
    ".config/nvim/lua/config/options.lua".source = ../home/.config/nvim/lua/config/options.lua;
    ".config/zed/settings.json".source = ../home/.config/zed/settings.json;
    "Library/Application Support/Zed/extensions/installed/gno" = {
      source = zedGno;
      recursive = true;
    };
    ".local/bin/weekly-disk-maintenance" = {
      source = ../home/.local/bin/weekly-disk-maintenance;
      executable = true;
    };
    # Overseer checks here even if Tern was launched with a minimal GUI PATH.
    ".local/bin/wt".source = "${pkgs.worktrunk}/bin/wt";

    ".oh-my-zsh" = {
      source = ohMyZsh;
      recursive = true;
    };
  };

  home.activation.deployNixConfigSkills = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    run env "PATH=${
      lib.makeBinPath [
        pkgs.git
        pkgs.rsync
      ]
    }:/usr/bin:/bin:$PATH" \
      ${pkgs.bash}/bin/bash ${../scripts/apm/setup-apm.sh} ${apmInputs} ${apm}/bin/apm
  '';

  home.activation.createScreenshotsDirectory = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    $DRY_RUN_CMD mkdir -p "$HOME/Pictures/Screenshots"
  '';

  # Home Manager removes the old managed symlink before seeding the writable file.
  home.activation.seedKarabinerConfig =
    let
      config = ../home/.config/karabiner/karabiner.json;
    in
    lib.hm.dag.entryAfter [ "linkGeneration" ] ''
      run ${pkgs.writeShellScript "seed-karabiner-config" (builtins.readFile ../scripts/karabiner/seed-config.sh)} \
        ${config} \
        "$HOME/.config/karabiner" \
        ${builtins.hashFile "sha256" config}
    '';

  home.activation.updateDockStacks = lib.hm.dag.entryAfter [ "linkGeneration" ] ''
    run ${pkgs.writeShellScript "update-dock-stacks" (builtins.readFile ../scripts/dock/update-stacks.sh)} \
      ${../scripts/dock/create-stack-aliases.js} \
      ${lib.escapeShellArg homeDirectory} \
      ${lib.escapeShellArg (builtins.toJSON dockStackAliases)} \
      ${lib.escapeShellArg (builtins.toJSON retiredDockStackAliases)}
  '';

  home.activation.applyTerminalPreferences = lib.hm.dag.entryAfter [ "linkGeneration" ] ''
    $DRY_RUN_CMD /usr/bin/defaults import com.apple.Terminal "$HOME/.config/terminal/com.apple.Terminal.plist"
  '';
}
