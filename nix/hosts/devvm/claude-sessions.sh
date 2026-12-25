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
# Both on tmpfs, so they're gone after a boot. The first marks this boot's
# restore as done (a restart of this service alone must not bring back a
# session that was closed on purpose) and holds the sessions that didn't come
# up. The second lists the ones already launched, so a restart in the middle of
# a restore doesn't start a second copy.
restored="$XDG_RUNTIME_DIR/claude-sessions-restored"
launched="$XDG_RUNTIME_DIR/claude-sessions-launched"
claude="$HOME/.local/bin/claude"
interval="${CLAUDE_SESSIONS_INTERVAL:-60}"
network_tries="${CLAUDE_SESSIONS_NETWORK_TRIES:-360}"
start_tries="${CLAUDE_SESSIONS_START_TRIES:-60}"
# A session that doesn't come up is tried again at this many boots.
max_boots=5
pending='[]'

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

# The flags a process was started with that a resume wouldn't bring back, as a
# JSON array of names. Claude Code doesn't restore --settings, --tools,
# --disallowedTools and the like, so resuming such a session could give it more
# than it had: anything not known to be harmless counts. Only known names are
# printed, since anything else may be a value, and values may be secrets.
extra_flags() {
  local -a args
  local arg
  mapfile -d '' -t args 2>/dev/null <"/proc/$1/cmdline" || return 1
  [ "${#args[@]}" -gt 0 ] || return 1
  for arg in "${args[@]:1}"; do
    case "${arg%%=*}" in
      --resume | -r | --continue | -c | --remote-control | --rc | --name | -n) ;;
      --permission-mode | --model | --effort | --worktree | -w) ;;
      --settings | --setting-sources | --tools | --allowedTools | --allowed-tools | \
        --disallowedTools | --disallowed-tools | --mcp-config | --strict-mcp-config | \
        --add-dir | --agent | --agents | --plugin-dir | --system-prompt | \
        --append-system-prompt | --dangerously-skip-permissions | \
        --allow-dangerously-skip-permissions)
        printf '%s\n' "${arg%%=*}"
        ;;
      -*) echo "(other)" ;;
    esac
  done | jq -Rnc '[inputs] | unique'
}

# The running sessions as a JSON array. "terminal" sessions were started with
# `claude` (tmux or not); "server" ones by claude-remote-control.
running() {
  local file entry pid start flags
  for file in "$registry"/*.json; do
    entry=$(jq -ce 'select(.kind == "interactive" and .pid and .procStart
      and .sessionId and .cwd)' "$file" 2>/dev/null) || continue
    pid=$(jq -r .pid <<<"$entry")
    start=$(jq -r .procStart <<<"$entry")
    alive "$pid" "$start" || continue
    flags=$(extra_flags "$pid") || continue
    jq -c --argjson flags "$flags" '{
      sessionId, cwd, $flags,
      name: (if .nameSource == "user" then .name else "" end),
      tmux: ((.tmux // "" | split(":@")[0]) // ""),
      origin: (if .entrypoint == "cli" then "terminal" else "server" end)
    }' <<<"$entry"
  done | jq -cs 'unique_by(.sessionId)'
}

is_running() {
  running | jq -e --arg id "$1" 'any(.[]; .sessionId == $id)' >/dev/null
}

# True unless this user manager or the machine is going down, or its state
# can't be read.
staying_up() {
  local scope state
  for scope in --system --user; do
    state=$(systemctl "$scope" is-system-running 2>/dev/null) || true
    case "$state" in
      initializing | starting | running | degraded) ;;
      *) return 1 ;;
    esac
  done
}

save_pending() {
  printf '%s\n' "$pending" >"$restored.new"
  mv "$restored.new" "$restored"
}

save() {
  local list
  list=$(running)
  # Checked after reading: sessions that ended because the machine is going
  # down must stay on the list.
  staying_up || return 0
  # Sessions that didn't come up after this boot stay listed until they run.
  pending=$(jq -nc --argjson run "$list" --argjson pending "$pending" \
    '$pending | map(select(.sessionId as $id | all($run[]; .sessionId != $id)))')
  save_pending
  list=$(jq -nc --argjson run "$list" --argjson pending "$pending" '$run + $pending')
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

# Resumes one session in tmux. Fails if it should be tried again at the next
# boot.
resume() {
  local entry="$1" id cwd name tmux_name tries i
  id=$(jq -r .sessionId <<<"$entry")
  cwd=$(jq -r .cwd <<<"$entry")
  name=$(jq -r .name <<<"$entry")
  tmux_name=$(jq -r .tmux <<<"$entry")

  if is_running "$id"; then
    echo "$id is already running"
    return 0
  fi

  touch "$launched"
  if grep -q "^$id " "$launched"; then
    tmux_name=$(grep "^$id " "$launched" | tail -n 1 | cut -d ' ' -f 2)
  else
    if [ ! -d "$cwd" ]; then
      echo "$id not resumed: its folder $cwd is gone"
      return 0
    fi

    # No --permission-mode: a resume restores the mode the session was in,
    # and the flag would override it.
    local -a command=("$claude" --resume "$id" --remote-control)
    if [ -n "$name" ] && [ "${name#-}" = "$name" ]; then
      command+=("$name")
    fi
    # tmux reads a trailing ; in any argument as the end of its command.
    for i in "${!command[@]}"; do
      if [ "${command[i]%;}" != "${command[i]}" ]; then
        command[i]="${command[i]%;}\\;"
      fi
    done

    # tmux expands # in a session name (and in -c, hence the cd below),
    # including #(command), so only plain names are reused.
    if ! [[ "$tmux_name" =~ ^[A-Za-z0-9_][A-Za-z0-9_-]*$ ]] ||
      tmux has-session -t "=$tmux_name" 2>/dev/null; then
      tmux_name="rc-${id%%-*}"
    fi
    echo "$id $tmux_name" >>"$launched"
    # In a scope of its own: the first call starts the tmux server, which would
    # otherwise be killed with this service.
    if ! (cd -- "$cwd" && systemd-run --user --scope --collect --quiet --expand-environment=no -- \
      tmux new-session -d -s "$tmux_name" -x 200 -y 50 "${command[@]}"); then
      echo "$id not resumed: tmux session $tmux_name didn't start"
      return 1
    fi
  fi

  for ((tries = 0; tries < start_tries; tries++)); do
    if is_running "$id"; then
      echo "$id resumed (tmux session $tmux_name)"
      return 0
    fi
    sleep 1
  done
  if tmux has-session -t "=$tmux_name" 2>/dev/null; then
    echo "$id isn't up yet, it may be asking something: tmux attach -t $tmux_name"
  else
    echo "$id didn't start: claude exited"
  fi
  return 1
}

restore() {
  local entry tries failed=()
  [ -s "$saved" ] || return 0
  # Kept for a look back, since the list is replaced once this is done.
  cp "$saved" "$state_dir/before-boot.json" || echo "couldn't keep a copy of the list"

  # After a power cut the router and the resolvers may take longer than this
  # VM. Any HTTP answer will do; give up waiting after about an hour.
  for ((tries = 0; tries < network_tries; tries++)); do
    if curl --silent --output /dev/null --max-time 5 https://api.anthropic.com/; then
      break
    fi
    sleep 10
  done

  while read -r entry <&3; do
    if [ "$(jq -r .origin <<<"$entry")" != terminal ]; then
      jq -r '"\(.sessionId) was a server session in \(.cwd): left to claude-remote-control"' <<<"$entry"
    elif [ "$(jq -r '.flags | length' <<<"$entry")" != 0 ]; then
      jq -r '"\(.sessionId) not resumed: it was started with \(.flags | join(" ")), which a resume drops. In \(.cwd), run claude --resume \(.sessionId) with those flags"' <<<"$entry"
    elif ! resume "$entry"; then
      failed+=("$(jq -c '.boots = (.boots // 0) + 1' <<<"$entry")")
    fi
  done 3< <(jq -c '.[]' "$saved")

  if [ "${#failed[@]}" -gt 0 ]; then
    pending=$(printf '%s\n' "${failed[@]}" |
      jq -sc --argjson max "$max_boots" 'map(select(.boots < $max))')
  fi
}

mkdir -p "$state_dir"
if [ ! -e "$restored" ]; then
  restore
  save_pending
else
  pending=$(jq -ce 'arrays' "$restored" 2>/dev/null) || pending='[]'
fi
while true; do
  save
  sleep "$interval"
done
