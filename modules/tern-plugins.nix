{
  config,
  lib,
  osConfig,
  pkgs,
  ...
}:

let
  plugins = builtins.fromJSON (builtins.readFile ./tern-plugins.json);
  pluginDir = "Library/Application Support/Tern/plugins";
  validDirectory =
    directory:
    lib.all (part: part != "" && part != "." && part != "..") (lib.splitString "/" directory);

  githubSource =
    id: plugin:
    assert lib.assertMsg (plugin.source == "github") "Unknown source for Tern plugin ${id}.";
    assert lib.assertMsg (
      builtins.match "[0-9a-f]{40}" plugin.revision != null
      && builtins.match "sha256-[A-Za-z0-9+/]{43}=" plugin.hash != null
    ) "Tern plugin ${id} needs a full Git revision and a SHA-256 SRI hash.";
    pkgs.fetchzip {
      url = "https://github.com/${plugin.repository}/archive/${plugin.revision}.tar.gz";
      inherit (plugin) hash;
    };

  # GUI launches can inherit a minimal PATH without the managed Python or omp.
  omp = osConfig.workstation.omp;
  sterna = pkgs.runCommand "sterna-source" { } (
    ''
      cp -R --no-preserve=mode ${githubSource "sterna" plugins.sterna} "$out"
      substituteInPlace "$out/tern/host.luau" \
        --replace-fail 'tern.getenv("PATH") or "", "[^:]+"' '"${pkgs.python313}/bin:" .. (tern.getenv("PATH") or ""), "[^:]+"'
      substituteInPlace "$out/tern/window.luau" \
        --replace-fail 'else "python3")' 'else "${pkgs.python313}/bin/python3")'
      substituteInPlace "$out/omp-extension/waitingfor.ts" \
        --replace-fail ': ["python3"];' ': ["${pkgs.python313}/bin/python3"];'
    ''
    + lib.optionalString omp.enable ''
      substituteInPlace "$out/contents/scripts/sterna_fetch.py" \
        --replace-fail 'shutil.which("omp") if source' '(shutil.which("omp") or "${lib.getExe omp.package}") if source'
    ''
  );

  packageFor =
    id: plugin:
    let
      directory = plugin.directory or "";
      source =
        if plugin.source == "local" then
          assert lib.assertMsg (validDirectory directory)
            "Tern plugin ${id} needs a directory relative to home/.";
          ../home + "/${directory}"
        else
          assert lib.assertMsg (
            directory == "" || validDirectory directory
          ) "Invalid directory for Tern plugin ${id}.";
          "${if id == "sterna" then sterna else githubSource id plugin}"
          + lib.optionalString (directory != "") "/${directory}";
    in
    assert lib.assertMsg (
      builtins.match "[a-z][a-z0-9-]{0,31}" id != null
    ) "Invalid Tern plugin ID: ${id}.";
    pkgs.runCommand "tern-plugin-${id}"
      {
        inherit id source;
        nativeBuildInputs = [ pkgs.python3 ];
      }
      ''
        python3 -c 'import pathlib, sys, tomllib
        manifest = tomllib.loads((pathlib.Path(sys.argv[1]) / "plugin.toml").read_text(encoding="utf-8"))
        actual = manifest.get("id")
        if actual != sys.argv[2]:
            sys.exit(f"Expected Tern plugin ID {sys.argv[2]!r}, got {actual!r}")' "$source" "$id"
        ln -s "$source" "$out"
      '';
  overseerOmpSource = "${config.home.homeDirectory}/${pluginDir}/overseer/omp";
in
{
  home.file =
    lib.mapAttrs' (
      id: plugin: lib.nameValuePair "${pluginDir}/${id}" { source = packageFor id plugin; }
    ) plugins
    // lib.optionalAttrs (plugins ? sterna) {
      ".omp/agent/extensions/sterna-waitingfor.ts".source = "${sterna}/omp-extension/waitingfor.ts";
    };

  home.activation = {
    # Link the package after Home Manager places the pinned source, even if Tern never runs.
    registerOverseerOmp = lib.mkIf (omp.enable && plugins ? overseer) (
      lib.hm.dag.entryAfter [ "linkGeneration" ] ''
        run ${lib.getExe pkgs.bash} ${../scripts/tern/register-overseer-omp.sh} \
          ${lib.getExe omp.package} ${lib.getExe pkgs.jq} ${lib.escapeShellArg overseerOmpSource}
      ''
    );

    # Reject aliases for the same ID before Home Manager changes any files.
    checkTernPluginLinks = lib.mkIf (plugins != { }) (
      lib.hm.dag.entryBefore [ "checkLinkTargets" ] ''
        ${lib.getExe pkgs.python3} -B ${../scripts/tern/check-plugin-links.py} \
          ${lib.escapeShellArg "${config.home.homeDirectory}/${pluginDir}"} \
          ${lib.escapeShellArgs (builtins.attrNames plugins)}
      ''
    );
  };
}
