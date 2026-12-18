# devvm's base system: everything the first boot needs, and nothing heavy, so
# the image (devvm-base) stays small. toolchain.nix adds the rest in the full
# `devvm` configuration.
{
  lib,
  modulesPath,
  ...
}:
let
  # inventory/group_vars/all.yaml's ansible_user, the same user as the other
  # guests.
  user = "rtrox";

  # The host's address and its VLAN (apartment, trusted). Keep in step with
  # devvm.rtrox.io in inventory/hosts.yaml and the trusted VLAN in
  # inventory/sites.yaml: core infrastructure never depends on DHCP.
  address = "172.21.1.31";
  prefix = 16;
  gateway = "172.21.254.1";
  # The apartment's resolvers, as the runner uses them: the DNS VIP
  # (keepalived on ns3/ns4), then ns3 and ns4. No public fallback, so internal
  # names (pve, nas) always resolve.
  nameservers = [
    "172.21.99.10"
    "172.21.99.3"
    "172.21.99.4"
  ];
in
{
  imports = [ (modulesPath + "/profiles/qemu-guest.nix") ];

  system.stateVersion = "26.11";

  networking = {
    hostName = "devvm";
    domain = "rtrox.io";
    useDHCP = false;
    useNetworkd = true;
    firewall.allowedTCPPorts = [ 22 ];
  };

  systemd.network.networks."10-lan" = {
    # The VM's single virtio NIC.
    matchConfig.Name = "en*";
    address = [ "${address}/${toString prefix}" ];
    routes = [ { Gateway = gateway; } ];
    dns = nameservers;
    linkConfig.RequiredForOnline = "routable";
  };

  # BIOS boot from the virtio-scsi disk, as the Proxmox template attaches it
  # (scsi0 is /dev/sda; the qemu image module defaults to /dev/vda). The
  # serial console matches the template's vga = serial0.
  # GRUB's menu goes to the serial console too: with root locked and no user
  # password, picking an older generation there is the in-VM way back from a
  # bad generation (nix/README.md, "Break-glass").
  boot = {
    loader.grub = {
      devices = lib.mkForce [ "/dev/sda" ];
      splashImage = null;
      extraConfig = ''
        serial --unit=0 --speed=115200
        terminal_input serial console
        terminal_output serial console
      '';
    };
    kernelParams = [ "console=ttyS0,115200" ];
  };

  # The image's root partition is small; the clone's disk is bigger, so the
  # partition and file system grow at boot. The image module labels the root
  # partition `nixos`; the installed system mounts it by that label too.
  virtualisation.diskSize = lib.mkDefault 8192;
  boot.growPartition = true;
  fileSystems."/" = {
    device = "/dev/disk/by-label/nixos";
    fsType = "ext4";
    autoResize = true;
  };

  services.qemuGuest.enable = true;

  # Key-only SSH for the one user; nothing else listens (the firewall allows
  # only 22).
  services.openssh = {
    enable = true;
    settings = {
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
      PermitRootLogin = "no";
      AllowUsers = [ user ];
      X11Forwarding = false;
      MaxAuthTries = 3;
      LoginGraceTime = 30;
      # Drop dead connections instead of leaving them open for hours.
      ClientAliveInterval = 300;
      ClientAliveCountMax = 2;
    };
  };

  users.mutableUsers = false;
  users.users.${user} = {
    isNormalUser = true;
    extraGroups = [ "wheel" ];
    # The public keys from https://github.com/rtrox.keys, as the other guests
    # get them through cloud-init. Refresh the file when a key changes.
    openssh.authorizedKeys.keyFiles = [ ./authorized_keys ];
  };

  # Key-only logins and no password on the account, as on the other guests
  # (Ansible's sudo there is passwordless too). Only wheel may run sudo at all.
  security.sudo = {
    wheelNeedsPassword = false;
    execWheelOnly = true;
  };

  # Light kernel hardening that costs a dev box nothing.
  boot.kernel.sysctl = {
    "kernel.kptr_restrict" = 2;
    "kernel.dmesg_restrict" = 1;
    "kernel.kexec_load_disabled" = 1;
    "net.core.bpf_jit_harden" = 2;
    "net.ipv4.conf.all.rp_filter" = 1;
    "net.ipv4.conf.default.rp_filter" = 1;
    # The kernel honours a redirect if either `all` or the interface allows
    # it, so set `default` too (the NIC exists before sysctl runs, hence the
    # interface glob as well).
    "net.ipv4.conf.all.accept_redirects" = 0;
    "net.ipv4.conf.default.accept_redirects" = 0;
    "net.ipv4.conf.*.accept_redirects" = 0;
    "net.ipv4.conf.all.secure_redirects" = 0;
    "net.ipv4.conf.default.secure_redirects" = 0;
    "net.ipv4.conf.*.secure_redirects" = 0;
    "net.ipv4.conf.all.send_redirects" = 0;
    "net.ipv4.conf.default.send_redirects" = 0;
    "net.ipv4.conf.*.send_redirects" = 0;
    "net.ipv6.conf.all.accept_redirects" = 0;
    "net.ipv6.conf.default.accept_redirects" = 0;
    "net.ipv6.conf.*.accept_redirects" = 0;
    # Unprivileged user namespaces stay on: Claude Code's sandbox (bubblewrap)
    # needs them.
  };

  boot.tmp.cleanOnBoot = true;
  services.journald.settings.Journal.SystemMaxUse = "1G";

  nix.settings = {
    experimental-features = [
      "nix-command"
      "flakes"
    ];
    trusted-users = [ user ];
    allowed-users = [ "@wheel" ];
  };

  # Keep a week of generations to roll back to.
  nix.gc = {
    automatic = true;
    dates = "weekly";
    options = "--delete-older-than 7d";
  };
  boot.loader.grub.configurationLimit = 10;

  time.timeZone = "America/Los_Angeles";
}
