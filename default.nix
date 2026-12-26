{
  lib,
  python313Packages,
  fetchurl,
  dotnetCorePackages,
  autoPatchelfHook,
  procps,
  pipewire,
  v4l-utils,
  util-linux,
  lsof,
  stdenv,
  icu,
  game,
}:
let
  python = python313Packages;
  rosu = python.buildPythonPackage {
    pname = "rosu-pp-py";
    version = "4.0.2";
    format = "wheel";
    src = fetchurl {
      url = "https://files.pythonhosted.org/packages/b9/ca/ec273a93ad9c4ed3e1f57e431a9cd586c7ff5abc303e1a6d37be1f2da0f4/rosu_pp_py-4.0.2-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl";
      hash = "sha256-VJ8ZAecpZimYR62OrbzOy3psAaA38UFB3N6w4d7qbMI=";
    };
    pythonImportsCheck = [ "rosu_pp_py" ];
    nativeBuildInputs = [ autoPatchelfHook ];
    buildInputs = [ stdenv.cc.cc.lib ];
  };
in
python.buildPythonApplication {
  pname = "osu-coach";
  version = "0.1.0";
  src = lib.cleanSource ./.;
  pyproject = true;
  build-system = [ python.setuptools ];
  dependencies = [ rosu python.numpy ];
  nativeBuildInputs = [ dotnetCorePackages.sdk_10_0 ];
  nativeCheckInputs = [ python.pytestCheckHook procps util-linux ];
  GAME = game;
  postBuild = ''
    export DOTNET_CLI_HOME=$TMPDIR
    dotnet build bridge -c Release -o $out/lib/bridge -p:NuGetAudit=false
  '';
  preFixup = ''
    makeWrapperArgs+=(
      --set GAME ${game}
      --set OSU_COACH_BRIDGE "$out/lib/bridge/Bridge.dll"
      --prefix PATH : ${lib.makeBinPath [ dotnetCorePackages.runtime_10_0 procps lsof pipewire v4l-utils util-linux ]}
      --prefix LD_LIBRARY_PATH : ${game}:${lib.makeLibraryPath [ stdenv.cc.cc icu ]}
    )
  '';
  meta = {
    description = "Track local osu!lazer standard sessions and analyse replays to suggest practice maps";
    mainProgram = "osu-coach";
    platforms = [ "x86_64-linux" ];
    license = lib.licenses.mit;
  };
}
