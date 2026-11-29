{
  lib,
  runCommand,
  stdenvNoCC,
}:

runCommand "ego-lite"
  {
    meta = {
      description = "Ego Lite CLI launcher";
      homepage = "https://lite.ego.app/";
      license = lib.licenses.mit;
      platforms = [ "aarch64-darwin" ];
      mainProgram = "ego-browser";
    };
  }
  ''
    # The mutable GUI is installed separately, never fetched by a build.
    install -Dm755 ${../scripts/ego/ego-browser.sh} "$out/bin/ego-browser"
    substituteInPlace "$out/bin/ego-browser" --replace-fail '#!/usr/bin/env bash' '#!${stdenvNoCC.shell}'
  ''
