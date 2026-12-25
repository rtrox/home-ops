# Claude Code sessions survive a reboot or a power cut: a user service saves
# which ones are running every minute and, once per boot, resumes the ones
# started in a terminal, in tmux, with their history and Remote Control on.
# Sessions started from the app belong to claude-remote-control
# (toolchain.nix) and are only logged. See nix/README.md, "Sessions after a
# reboot".
{ lib, pkgs, ... }:
let
  user = "rtrox";

  claude-sessions = pkgs.writeShellApplication {
    name = "claude-sessions";
    runtimeInputs = with pkgs; [
      coreutils
      curl
      gnugrep
      jq
      systemd
      tmux
    ];
    text = builtins.readFile ./claude-sessions.sh;
  };
in
{
  systemd.user.services.claude-sessions = {
    description = "Save and restore running Claude Code sessions";
    wantedBy = [ "default.target" ];
    unitConfig.ConditionPathExists = "%h/.local/bin/claude";
    # What the resumed sessions run with, the same as claude-remote-control's.
    environment.PATH = lib.mkForce "%h/.local/bin:%h/.local/share/mise/shims:/run/wrappers/bin:/etc/profiles/per-user/${user}/bin:/run/current-system/sw/bin";
    serviceConfig = {
      ExecStart = lib.getExe claude-sessions;
      Restart = "always";
      RestartSec = 30;
    };
  };
}
