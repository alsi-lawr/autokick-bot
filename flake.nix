{
  description = "Discord bot that kicks members inactive beyond a configured threshold";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems f;
      mkPythonEnv = pkgs: pkgs.python3.withPackages (ps: with ps; [ discordpy pytest ]);
      mkPackage = pkgs:
        let
          pythonEnv = mkPythonEnv pkgs;
        in
        pkgs.stdenv.mkDerivation {
          pname = "autokick-bot";
          version = "0.1.0";
          src = pkgs.lib.cleanSourceWith {
            src = ./.;
            filter = path: type:
              let
                base = baseNameOf path;
              in
              base != ".git"
              && base != ".agent-workspace"
              && base != "AGENTS.md"
              && base != "__pycache__"
              && base != ".pytest_cache"
              && base != "result"
              && builtins.match "result-.*" base == null
              && !(pkgs.lib.hasSuffix ".pyc" base)
              && !(pkgs.lib.hasSuffix ".db" base);
          };
          nativeBuildInputs = [ pythonEnv pkgs.makeWrapper ];
          buildPhase = "true";
          checkPhase = "python -m pytest -q";
          doCheck = true;
          installPhase = ''
            runHook preInstall
            mkdir -p $out/lib/autokick-bot $out/bin
            cp -R autokick $out/lib/autokick-bot/
            makeWrapper ${pythonEnv}/bin/python $out/bin/autokick-bot \
              --set PYTHONPATH "$out/lib/autokick-bot" \
              --add-flags "-m autokick"
            runHook postInstall
          '';
        };
    in
    {
      packages = forAllSystems (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = mkPackage pkgs;
        });
      apps = forAllSystems (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = {
            type = "app";
            program = "${mkPackage pkgs}/bin/autokick-bot";
          };
        });
      devShells = forAllSystems (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = pkgs.mkShell {
            packages = [ (mkPythonEnv pkgs) ];
          };
        });
      checks = forAllSystems (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = mkPackage pkgs;
        });
    };
}
