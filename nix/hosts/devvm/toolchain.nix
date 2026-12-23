# The full devvm on top of the base (default.nix): the home-ops toolchain, the
# shell, home-manager and the /home backup. Applied with
# `nixos-rebuild switch --flake .#devvm`, never baked into the image.
{ lib, pkgs, ... }:
let
  user = "rtrox";
in
{
  environment.systemPackages = with pkgs; [
    # The repo's own tool manager: `mise install` in a checkout pins the same
    # versions as .mise.toml, so these system copies are only a fallback.
    mise
    git
    gh
    jq
    yq-go
    go-task
    age
    sops

    # Infrastructure
    opentofu
    terramate
    ansible
    kubectl
    kustomize
    kubernetes-helm
    fluxcd
    talosctl
    doppler

    # Long-running sessions that outlive an SSH connection or a laptop. Claude
    # Code itself comes from its native installer into ~/.local/bin, so it can
    # update itself (the Nix store is read-only; nix/README.md). Its sandbox
    # needs bubblewrap and socat on Linux.
    tmux
    bubblewrap
    socat

    # /home backups (below) and restores.
    kopia

    # Dotfiles stay in chezmoi, as on the laptop. Their zshrc uses starship
    # when it's installed (pure otherwise) and loads atuin's plugin; antidote
    # comes from its own clone in ~/.antidote, as the dotfiles expect.
    chezmoi
    starship
    atuin

    ripgrep
    fd
    vim
    curl
  ];

  programs.zsh.enable = true;
  users.users.${user} = {
    shell = pkgs.zsh;
    # User services and tmux sessions keep running with nobody logged in, and
    # start again after a reboot.
    linger = true;
  };

  # Daily upgrade to what main declares. The lock only moves through the
  # weekly flake-update PR, so this applies exactly what was reviewed and
  # merged. A reboot happens only when the kernel or initrd changed, and only
  # in the early-morning window.
  system.autoUpgrade = {
    enable = true;
    flake = "github:rtrox/home-ops?dir=nix#devvm";
    dates = "04:00";
    randomizedDelaySec = "30min";
    allowReboot = true;
    rebootWindow = {
      lower = "04:00";
      upper = "05:30";
    };
  };

  # mise runs downloaded binaries (tofu, talosctl, ...) that expect a normal
  # dynamic linker.
  programs.nix-ld.enable = true;

  home-manager = {
    useGlobalPkgs = true;
    useUserPackages = true;
    users.${user} = {
      home.stateVersion = "26.11";
      # Dotfiles come from chezmoi; home-manager is here for what has to be
      # declared next to the system (none yet).
    };
  };

  # Claude Code's Remote Control server: while it runs, new sessions can be
  # started on this VM from the Claude app (Code tab, Devices) or
  # claude.ai/code (environment selector, Remote Control). Each session gets
  # its own git worktree of the home-ops checkout. It's a user service, so it
  # runs as the user with their login, and lingering starts it at boot. It
  # exits after about 10 minutes without network; systemd restarts it. Waits
  # for the one-time setup in nix/README.md (install, /login, enabling Remote
  # Control, trusting the folder), which needs a terminal.
  systemd.user.services.claude-remote-control = {
    description = "Claude Code Remote Control server (home-ops)";
    # No network-online.target in the user manager; Restart covers a start
    # before the network is up.
    wantedBy = [ "default.target" ];
    unitConfig = {
      ConditionPathExists = [
        "%h/.local/bin/claude"
        "%h/home-ops/.git"
      ];
    };
    # The system's tools plus the user's own (~/.local/bin, mise shims).
    # systemd expands %h in Environment=.
    environment.PATH = lib.mkForce "%h/.local/bin:%h/.local/share/mise/shims:/run/wrappers/bin:/etc/profiles/per-user/${user}/bin:/run/current-system/sw/bin";
    # A switch or the nightly auto-upgrade doesn't restart it, so a running
    # session isn't cut off mid-turn; a new config takes effect at the next
    # reboot or `systemctl --user restart claude-remote-control`.
    restartIfChanged = false;
    serviceConfig = {
      WorkingDirectory = "%h/home-ops";
      # No --no-create-session-in-dir: with it, stopping the server archives
      # its sessions, so none came back after a restart. Without it, a
      # restarted server brings back every session it was serving (within
      # about four hours of the stop), and each start also opens one session
      # in the main checkout.
      # --permission-mode auto: the owner's choice (Dec 2026, replacing
      # default). The repo's .claude/settings.json ask rules (applies, kubectl
      # and flux mutations, Doppler writes, gh workflow run) still prompt in
      # every mode, and its deny rules still hold.
      ExecStart = "%h/.local/bin/claude remote-control --name devvm --spawn worktree --permission-mode auto";
      # Stop it the documented way (Ctrl+C). After a SIGKILL the folder stays
      # marked as served for a couple of minutes, and restarts fail until then.
      KillSignal = "SIGINT";
      TimeoutStopSec = 60;
      Restart = "always";
      RestartSec = 30;
    };
  };

  # Hourly Kopia snapshot of /home/<user> to the NAS's repository server, as
  # the user (connection and password set up once by hand: nix/README.md).
  # Skips quietly until that setup exists.
  systemd.services.kopia-home = {
    description = "Kopia snapshot of /home/${user}";
    unitConfig.ConditionPathExists = "/home/${user}/.config/kopia/repository.config";
    serviceConfig = {
      Type = "oneshot";
      User = user;
      Nice = 10;
      IOSchedulingClass = "idle";
      ExecStart = "${pkgs.kopia}/bin/kopia snapshot create /home/${user}";
    };
  };

  systemd.timers.kopia-home = {
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "hourly";
      RandomizedDelaySec = "10m";
      Persistent = true;
    };
  };
}
