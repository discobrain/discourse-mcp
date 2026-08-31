{
  description = "discourse-mcp — a stdlib MCP stdio server giving an AI agent forum tools on a single Discourse site";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin" ];
      forAll = f: nixpkgs.lib.genAttrs systems (s: f nixpkgs.legacyPackages.${s});
    in
    {
      packages = forAll (pkgs: {
        default = pkgs.python3.pkgs.buildPythonApplication {
          pname = "discourse-mcp";
          version = "0.1.0";
          pyproject = true;
          src = ./.;
          nativeBuildInputs = [ pkgs.python3.pkgs.setuptools ];
          doCheck = false;   # stdlib only; see `nix run .#selftest`
        };
      });

      apps = forAll (pkgs:
        let pkg = self.packages.${pkgs.system}.default; in
        {
          # nix run .            -> run the MCP server on stdio
          default = { type = "app"; program = "${pkg}/bin/discourse-mcp"; };
          # nix run .#selftest   -> prove the MCP wire + tool dispatch, zero deps
          selftest = {
            type = "app";
            program = "${pkgs.writeShellApplication {
              name = "discourse-mcp-selftest";
              runtimeInputs = [ pkg ];
              text = ''exec ${pkg}/bin/discourse-mcp selftest'';
            }}/bin/discourse-mcp-selftest";
          };
        });

      devShells = forAll (pkgs: {
        default = pkgs.mkShell {
          packages = [ pkgs.python3 pkgs.jq ];
          shellHook = ''echo "discourse-mcp dev shell — python -m discourse_mcp <selftest|tools|run>"'';
        };
      });
    };
}
