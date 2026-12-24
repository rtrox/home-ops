{
  # NixOS hosts of home-ops (#2801). One host today: devvm, the development VM
  # on pve. See nix/README.md.
  description = "home-ops NixOS hosts";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
    home-manager = {
      url = "github:nix-community/home-manager/release-26.11";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      home-manager,
      ...
    }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
    in
    {
      nixosConfigurations = {
        # The whole machine: base plus the toolchain and home-manager. Applied
        # on the VM with `nixos-rebuild switch --flake .#devvm` (nix/README.md).
        devvm = nixpkgs.lib.nixosSystem {
          inherit system;
          modules = [
            home-manager.nixosModules.home-manager
            ./hosts/devvm
            ./hosts/devvm/toolchain.nix
            ./hosts/devvm/claude-sessions.nix
          ];
        };

        # Only what the first boot needs (user, SSH, network, guest agent,
        # flakes), so the image stays small. The proxmox stack clones it; the
        # first `nixos-rebuild switch --flake .#devvm` brings the rest.
        devvm-base = nixpkgs.lib.nixosSystem {
          inherit system;
          modules = [ ./hosts/devvm ];
        };
      };

      packages.${system} = {
        # qcow2, BIOS boot, the same shape as the Debian template's disk.
        devvm-image = self.nixosConfigurations.devvm-base.config.system.build.images.qemu;
      };

      formatter.${system} = pkgs.nixfmt;

      # `nix flake check` builds both systems' toplevel, so a broken full
      # config fails CI even though only the base goes into the image.
      checks.${system} = {
        devvm = self.nixosConfigurations.devvm.config.system.build.toplevel;
        devvm-base = self.nixosConfigurations.devvm-base.config.system.build.toplevel;
      };
    };
}
