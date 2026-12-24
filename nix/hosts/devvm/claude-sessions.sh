# Brings Claude Code sessions back after a reboot or a power cut, then keeps a
# list of the running ones. Run by the claude-sessions user service
# (claude-sessions.nix), which wraps it with writeShellApplication (bash,
# errexit, nounset, pipefail, shellcheck).
#
# The list comes from Claude Code's own registry, ~/.claude/sessions/<pid>.json
# (one file per running process). That format isn't documented, so an entry
# that lacks a field is skipped, never guessed.

registry="$HOME/.claude/sessions"
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/claude-sessions"
saved="$state_dir/running.json"
# On tmpfs, so it's gone after a boot: a restart of this service alone must
# not bring back a session that was closed on purpose.
restored="$XDG_RUNTIME_DIR/claude-sessions-restored"
claude="$HOME/.local/bin/claude"
interval="${CLAUDE_SESSIONS_INTERVAL:-60}"
network_tries="${CLAUDE_SESSIONS_NETWORK_TRIES:-360}"
start_tries="${CLAUDE_SESSIONS_START_TRIES:-60}"

# True if the registry's pid is still the process that wrote the entry: after
# a power cut the old files are still there and their pids may be reused.
alive() {
  local pid="$1" start="$2" stat
  local -a fields
  stat=$(cat "/proc/$pid/stat" 2>/dev/null) || return 1
  # The command name (field 2) may hold spaces; field 22 is the start time.
  read -ra fields <<<"${stat##*) }"
  [ "${fields[19]}" = "$start" ]
}

# --permission-mode as the process was started with, empty if none. Only the
# modes that still ask or classify; never one that skips permissions.
permission_mode() {
  local -a args
  local i
  mapfile -d '' -t args 2>/dev/null <"/proc/$1/cmdline" || return 0
  for ((i = 0; i < ${#args[@]} - 1; i++)); do
    if [ "${args[i]}" = --permission-mode ]; then
      case "${args[i + 1]}" in
        auto | default | plan | acceptEdits) printf '%s' "${args[i + 1]}" ;;
      esac
      return 0
    fi
  done
}

# The running sessions as a JSON array. "terminal" sessions were started with
# `claude` (tmux or not); "server" ones by claude-remote-control.
running() {
  local file entry pid start mode
  for file in "$registry"/*.json; do
    entry=$(jq -ce 'select(.kind == "interactive" and .pid and .procStart
      and .sessionId and .cwd)' "$file" 2>/dev/null) || continue
    pid=$(jq -r .pid <<<"$entry")
    start=$(jq -r .procStart <<<"$entry")
    alive "$pid" "$start" || continue
    mode=$(permission_mode "$pid")
    jq -c --arg mode "$mode" '{
      sessionId, cwd, $mode,
      name: (if .nameSource == "user" then .name else "" end),
      tmux: ((.tmux // "" | split(":@")[0]) // ""),
      origin: (if .entrypoint == "cli" then "terminal" else "server" end)
    }' <<<"$entry"
  done | jq -cs 'unique_by(.sessionId)'
}

is_running() {
  running | jq -e --arg id "$1" 'any(.[]; .sessionId == $id)' >/dev/null
}

save() {
  local list
  list=$(running)
  # Checked after reading: sessions that ended because the machine is going
  # down must stay on the list.
  if [ "$(systemctl is-system-running 2>/dev/null)" = stopping ] ||
    [ "$(systemctl --user is-system-running 2>/dev/null)" = stopping ]; then
    return 0
  fi
  if [ -f "$saved" ] && [ "$list" = "$(cat "$saved")" ]; then
    return 0
  fi
  # Synced before and after the rename, so a power cut leaves the old list or
  # the new one, never an empty file.
  printf '%s\n' "$list" >"$saved.new"
  sync "$saved.new"
  mv "$saved.new" "$saved"
  sync "$state_dir"
}

resume() {
  local entry="$1" id cwd mode name tmux_name tries
  id=$(jq -r .sessionId <<<"$entry")
  cwd=$(jq -r .cwd <<<"$entry")
  mode=$(jq -r .mode <<<"$entry")
  name=$(jq -r .name <<<"$entry")
  tmux_name=$(jq -r .tmux <<<"$entry")

  if is_running "$id"; then
    echo "$id is already running"
    return 0
  fi
  if [ ! -d "$cwd" ]; then
    echo "$id not resumed: its folder $cwd is gone"
    return 0
  fi

  local -a command=("$claude" --resume "$id" --remote-control)
  if [ -n "$name" ] && [ "${name#-}" = "$name" ]; then
    command+=("$name")
  fi
  if [ -n "$mode" ]; then
    command+=(--permission-mode "$mode")
  fi

  if [ -z "$tmux_name" ] || tmux has-session -t "=$tmux_name" 2>/dev/null; then
    tmux_name="rc-${id%%-*}"
  fi
  # In a scope of its own: the first call starts the tmux server, which would
  # otherwise be killed with this service.
  if ! systemd-run --user --scope --collect --quiet -- \
    tmux new-session -d -s "$tmux_name" -x 200 -y 50 -c "$cwd" "${command[@]}"; then
    echo "$id not resumed: tmux session $tmux_name didn't start"
    return 0
  fi

  for ((tries = 0; tries < start_tries; tries++)); do
    if is_running "$id"; then
      echo "$id resumed in tmux session $tmux_name"
      return 0
    fi
    sleep 1
  done
  echo "$id didn't come up; look at it with: tmux attach -t $tmux_name"
}

restore() {
  local entry tries
  [ -s "$saved" ] || return 0
  # Kept for a look back, since the list is replaced once this is done.
  cp "$saved" "$state_dir/before-boot.json"

  # After a power cut the router and the resolvers may take longer than this
  # VM. Any HTTP answer will do; give up waiting after about an hour.
  for ((tries = 0; tries < network_tries; tries++)); do
    if curl --silent --output /dev/null --max-time 5 https://api.anthropic.com/; then
      break
    fi
    sleep 10
  done

  while read -r entry <&3; do
    if [ "$(jq -r .origin <<<"$entry")" = terminal ]; then
      resume "$entry"
    else
      jq -r '"\(.sessionId) was a server session in \(.cwd): left to claude-remote-control"' <<<"$entry"
    fi
  done 3< <(jq -c '.[]' "$saved")
}

mkdir -p "$state_dir"
if [ ! -e "$restored" ]; then
  restore
  touch "$restored"
fi
while true; do
  save
  sleep "$interval"
done
