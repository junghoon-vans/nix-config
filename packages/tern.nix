{
  lib,
  stdenvNoCC,
  fetchurl,
  unzip,
}:

let
  release = (builtins.fromJSON (builtins.readFile ../release-pins.json)).tern;
in

stdenvNoCC.mkDerivation {
  pname = "tern";
  inherit (release) version;

  src = fetchurl {
    url = "https://github.com/stencil-hq/tern/releases/download/v${release.version}/Tern-${release.version}-macos-arm64.zip";
    inherit (release) hash;
  };

  nativeBuildInputs = [ unzip ];
  sourceRoot = ".";

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/Applications" "$out/bin"
    mv Tern.app "$out/Applications/"
    ln -s ../Applications/Tern.app/Contents/MacOS/tern "$out/bin/tern"
    runHook postInstall
  '';

  # Keep the upstream signature on the app and its bundled helpers intact.
  dontFixup = true;

  meta = {
    description = "Native terminal with persistent sessions and Oh My Pi integration";
    homepage = "https://stencil.so/tern";
    license = lib.licenses.mit;
    mainProgram = "tern";
    platforms = [ "aarch64-darwin" ];
  };
}
