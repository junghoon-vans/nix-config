{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.workstation.omp;
  releasePins = builtins.fromJSON (builtins.readFile ../release-pins.json);
  ompRelease = releasePins.omp;
  monitorRelease = releasePins.omp-pr-monitor;
  wikiRelease = releasePins.obsidian-wiki;
  wiki = pkgs.python313.pkgs.buildPythonApplication {
    pname = "obsidian-wiki";
    inherit (wikiRelease) version;
    format = "wheel";
    src = pkgs.fetchurl {
      url = "https://files.pythonhosted.org/packages/py3/o/obsidian-wiki/obsidian_wiki-${wikiRelease.version}-py3-none-any.whl";
      inherit (wikiRelease) hash;
    };
    makeWrapperArgs = [
      "--set"
      "OBSIDIAN_WIKI_NO_UPDATE_CHECK"
      "1"
    ];
    meta = {
      description = "CLI for an agent-maintained Obsidian knowledge wiki";
      homepage = "https://github.com/Ar9av/obsidian-wiki";
      license = lib.licenses.mit;
      mainProgram = "obsidian-wiki";
    };
  };
  wikiSkills = "${wiki}/${pkgs.python313.sitePackages}/obsidian_wiki/_data/skills";
  user = config.system.primaryUser;
  egoSkill = "${config.workstation.ego.package}/share/ego-browser";
  unslopUiSource = pkgs.fetchFromGitHub {
    owner = "heydamir";
    repo = "unslop";
    rev = "86c7e48a902b3ebab404a79489efdf16ae068773";
    hash = "sha256-QXzzfgelQU/rDVDEPJfwhVTEQwwLCs/Bdc04Tjfe3Sk=";
  };
  # APM aliases rename directories only; OMP discovers the frontmatter name.
  unslopUiSkill = pkgs.runCommand "omp-unslop-ui-skill" { } ''
    cp -R ${unslopUiSource}/skills/unslop "$out"
    chmod u+w "$out" "$out/SKILL.md"
    cp ${unslopUiSource}/LICENSE "$out/LICENSE"
    substituteInPlace "$out/SKILL.md" --replace-fail $'name: unslop\n' $'name: unslop-ui\n'
  '';
  monitor = pkgs.fetchzip {
    url = "https://registry.npmjs.org/@sesori/pr-monitor-pi/-/pr-monitor-pi-${monitorRelease.version}.tgz";
    inherit (monitorRelease) hash;
  };
  ompConfig = pkgs.writeText "omp-config.yml" ''
    ${builtins.readFile ../home/.omp/agent/config.yml}
    extensions:
      - ${monitor}
  '';
  omp = pkgs.stdenvNoCC.mkDerivation {
    pname = "omp";
    inherit (ompRelease) version;
    src = pkgs.fetchurl {
      url = "https://github.com/can1357/oh-my-pi/releases/download/v${ompRelease.version}/omp-darwin-arm64";
      inherit (ompRelease) hash;
    };
    dontUnpack = true;
    nativeBuildInputs = [ pkgs.makeWrapper ];
    meta.mainProgram = "omp";
    installPhase = ''
      install -Dm755 "$src" "$out/bin/omp"
      wrapProgram "$out/bin/omp" \
        --prefix PI_CONFIG_FILES : ${ompConfig} \
        --set SESORI_PR_MONITOR_AUTO_MERGE 0
    '';
  };
in
{
  options.workstation.omp = {
    enable = lib.mkEnableOption "Oh My Pi";
    package = lib.mkOption {
      type = lib.types.package;
      default = omp;
      description = "Pinned OMP executable shared by interactive and ACP sessions.";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [
      cfg.package
      wiki
    ];
    home-manager.users.${user}.home.file = {
      ".config/pr-monitor/config.json".text = builtins.toJSON {
        pollIntervalSeconds = 30;
        debounceMinutes = 0.1;
        maxCiWaitMinutes = 0.1;
        readyLabel = false;
      };
      ".omp/agent/extensions/agent-wiki.ts".source = ../home/.omp/agent/extensions/agent-wiki.ts;
      ".omp/agent/extensions/pr-workflow.ts".source = ../home/.omp/agent/extensions/pr-workflow.ts;
      ".omp/agent/skills/ego-browser".source = egoSkill;
      ".omp/agent/skills/pr-workflow".source = ../home/.omp/agent/skills/pr-workflow;
      ".omp/agent/skills/unslop-ui".source = unslopUiSkill;
      ".omp/agent/skills/llm-wiki".source = "${wikiSkills}/llm-wiki";
      ".omp/agent/skills/wiki-capture".source = "${wikiSkills}/wiki-capture";
      ".omp/agent/skills/wiki-query".source = "${wikiSkills}/wiki-query";
      ".omp/agent/mcp.json".source = ../home/.omp/agent/mcp.json;
    };
  };
}
