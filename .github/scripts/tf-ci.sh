#!/usr/bin/env bash
# Shared helpers for the terraform-plan, terraform-apply and terraform-drift
# workflows. Source this file (`source .github/scripts/tf-ci.sh`); it only
# defines functions and has no side effects.
#
# home-ops is public, so nothing here may print a value read from Doppler,
# state or a live API: jq errors are discarded (they can quote the input),
# every secret is masked as soon as it is assigned, and every failure is a
# generic message.

tf_fail() { echo "::error::could not read the CI credentials from Doppler"; exit 1; }

# tf_get EXPR: print a jq field of the JSON on stdin, or fail without output.
tf_get() { jq -er "$1" 2>/dev/null; }

# tf_set_secret_env masks the value in every later log line and exports it to
# later steps; tf_set_env is for non-secrets (masking "ci" or "1" would blank
# them all over the log).
tf_set_secret_env() {
  echo "::add-mask::$2"
  printf '%s=%s\n' "$1" "$2" >> "$GITHUB_ENV"
}
tf_set_env() { printf '%s=%s\n' "$1" "$2" >> "$GITHUB_ENV"; }

# tf_doppler_secrets TOKEN: print the JSON of the config TOKEN is scoped to.
tf_doppler_secrets() {
  curl -fsS --max-time 30 -K - \
    "https://api.doppler.com/v3/configs/config/secrets/download?format=json" \
    <<<"header = \"Authorization: Bearer ${1}\"" 2>/dev/null
}

# tf_read_credentials TF_TOKEN R2_KEY [HOSTS_TOKEN | -KEY]
#
# Reads the tf-at-home config that TF_TOKEN is scoped to (ci, or ci-apply) and
# exports the backend credentials to later steps (GITHUB_ENV):
#   R2_KEY                  JSON secret {access_key_id, secret_access_key,
#                           endpoint}: R2_STATE_READONLY (ci) or
#                           R2_STATE_READWRITE (ci-apply)
#   TOFU_STATE_PASSPHRASE   the state/plan encryption passphrase
#   TOFU_STATE_PASSPHRASE_PREVIOUS  optional, only during a rotation: the old
#                           one, a read-only fallback (terramate.tm.hcl)
# Provider credentials are NOT read here: they differ per stack, so each stack
# loop calls tf_export_provider_env. For that, DOPPLER_TOKEN (TF_TOKEN) and
# TF_CI_HOSTS_TOKEN are exported. The third argument is the hosts-at-home
# token itself, or, when it starts with "-", the name of an OPTIONAL key in the
# tf-at-home config that holds it (ci-apply keeps it there, since an
# Environment has only the one secret).
tf_read_credentials() {
  local tf_token=$1 r2_key=$2 hosts=${3:-}
  local secrets r2 passphrase previous access_key secret_key endpoint
  echo "::add-mask::$tf_token"
  if [ -n "$hosts" ] && [ "${hosts#-}" = "$hosts" ]; then
    echo "::add-mask::$hosts"
  fi

  secrets=$(tf_doppler_secrets "$tf_token") || tf_fail
  r2=$(tf_get ".$r2_key" <<<"$secrets") || tf_fail
  passphrase=$(tf_get '.TOFU_STATE_PASSPHRASE' <<<"$secrets") || tf_fail
  echo "::add-mask::$passphrase"
  previous=$(tf_get '.TOFU_STATE_PASSPHRASE_PREVIOUS // empty' <<<"$secrets" || true)
  if [ -n "$previous" ]; then echo "::add-mask::$previous"; fi
  access_key=$(tf_get '.access_key_id' <<<"$r2") || tf_fail
  echo "::add-mask::$access_key"
  secret_key=$(tf_get '.secret_access_key' <<<"$r2") || tf_fail
  echo "::add-mask::$secret_key"
  endpoint=$(tf_get '.endpoint' <<<"$r2") || tf_fail
  if [ -n "$hosts" ] && [ "${hosts#-}" != "$hosts" ]; then
    hosts=$(tf_get ".${hosts#-}" <<<"$secrets" || true)
    if [ -n "$hosts" ]; then echo "::add-mask::$hosts"; fi
  fi
  unset secrets r2

  tf_set_secret_env AWS_ACCESS_KEY_ID "$access_key"
  tf_set_secret_env AWS_SECRET_ACCESS_KEY "$secret_key"
  tf_set_secret_env AWS_ENDPOINT_URL_S3 "$endpoint"
  tf_set_secret_env TF_VAR_state_passphrase "$passphrase"
  if [ -n "$previous" ]; then tf_set_secret_env TF_VAR_state_passphrase_previous "$previous"; fi
  tf_set_secret_env DOPPLER_TOKEN "$tf_token"
  if [ -n "$hosts" ]; then tf_set_secret_env TF_CI_HOSTS_TOKEN "$hosts"; fi
  # Terramate's update check phones home; not from this runner.
  tf_set_env TM_DISABLE_CHECKPOINT 1
}

# tf_add_mask LINE: register one line with ::add-mask::, escaped the way
# @actions/core escapes command data (% and CR; the runner unescapes them and
# splits lines on a bare CR). Whitespace-only lines are skipped: they carry no
# secret and would blank every space in the log.
tf_add_mask() {
  local line=$1
  [[ $line =~ [^[:space:]] ]] || return 0
  line=${line//%/%25}
  line=${line//$'\r'/%0D}
  echo "::add-mask::$line"
}

# tf_mask_value VALUE: register VALUE with ::add-mask:: line by line (a
# multi-line value is otherwise only masked per line). If VALUE is JSON (an
# object, array or string), its string leaves are masked too: GitHub masks only
# the exact registered string, so a provider error printing just a decoded
# password would otherwise leak. Each leaf is masked raw, JSON-escaped as jq
# writes it, and as Go writes it (<, > and & as <, >, &).
# Masked leaves: any of 8 or more characters, and any whose path has a key
# naming a secret (pass, passphrase, password, secret, token, key, credential,
# as a whole word: snake_case, kebab-case and camelCase parts count, e.g.
# api_key, apiKey or tokens) whatever its length. Other short leaves, numbers
# and booleans are left alone: masking "true", a port or a username would
# blank that text everywhere in the log. For a multi-line JSON object or
# array, the line loop skips lines under 8 characters (braces of pretty-printed
# JSON; the leaves are covered). Prints only ::add-mask:: lines, never an error
# that carries a value, and returns 0.
tf_mask_value() {
  local value=$1 line json=0
  if [[ $value == *$'\n'* ]] && jq -e 'type == "object" or type == "array"' <<<"$value" >/dev/null 2>&1; then json=1; fi
  while IFS= read -r line; do
    if [ "$json" = 1 ] && [ ${#line} -lt 8 ]; then continue; fi
    tf_add_mask "$line"
  done <<<"$value"
  jq -e 'type == "object" or type == "array" or type == "string"' <<<"$value" >/dev/null 2>&1 || return 0
  while IFS= read -r line; do
    tf_add_mask "$line"
  done < <(jq -r '
    def forms: ., (tojson | .[1:-1]),
      (tojson | .[1:-1] | gsub("<"; "\\u003c") | gsub(">"; "\\u003e") | gsub("&"; "\\u0026"));
    [ if type == "string" then forms
      else paths(strings) as $p | getpath($p) as $v
        | select(($v | length) >= 8
            or any($p[]; strings | gsub("(?<a>[a-z0-9])(?<b>[A-Z])"; "\(.a)_\(.b)")
              | test("(?i)(^|[_-])(pass|passwd|password|passphrase|secret|secrets|token|tokens|key|keys|credential|credentials)($|[_-])")))
        | $v | forms
      end ] | unique | .[]' <<<"$value" 2>/dev/null)
  return 0
}

# tf_export_provider_env: run in a stack's directory. Reads the stack's
# generated _provider_env.json ([{env, project, key}]) and exports each named
# variable into THIS shell (not GITHUB_ENV). Each value comes from the config
# its project's token is scoped to (tf-at-home: DOPPLER_TOKEN, hosts-at-home:
# TF_CI_HOSTS_TOKEN) and is masked first. Variables set for a previous stack
# are unset. Only the listed keys reach the environment; nothing is printed,
# and a failure is a generic message and return 1.
TF_PROVIDER_ENV_NAMES=()
tf_export_provider_env() {
  local n
  for n in "${TF_PROVIDER_ENV_NAMES[@]}"; do unset "$n"; done
  TF_PROVIDER_ENV_NAMES=()
  [ -f _provider_env.json ] || { echo "::error::no _provider_env.json (run terramate generate)"; return 1; }
  _tf_export_env_file _provider_env.json
}

# tf_export_apply_env: run in a stack's directory, after tf_export_provider_env
# and only right before `tofu apply`. Exports the apply-only credentials of the
# generated _apply_env.json (same shape; provider_apply_env in
# terramate.tm.hcl) on top of the provider ones. A stack without the file has
# none (returns 0). Plans never call it, so a plan never needs those keys and
# tf-at-home/ci doesn't hold them.
tf_export_apply_env() {
  [ -f _apply_env.json ] || return 0
  _tf_export_env_file _apply_env.json
}

# _tf_export_env_file FILE: the shared body of the two above. Appends to
# TF_PROVIDER_ENV_NAMES, so the next stack's tf_export_provider_env unsets
# these too.
_tf_export_env_file() {
  local file=$1 name project key token value rows
  local -A cache=()
  rows=$(jq -r 'if type == "array" and all(.[]; (.env | type) == "string" and (.project | type) == "string" and (.key | type) == "string")
    then .[] | [.env, .project, .key] | @tsv else error end' "$file" 2>/dev/null) \
    || { echo "::error::malformed $file"; return 1; }
  while IFS=$'\t' read -r name project key; do
    [ -n "$name" ] || continue
    case $project in
      tf-at-home) token=${DOPPLER_TOKEN:-} ;;
      hosts-at-home) token=${TF_CI_HOSTS_TOKEN:-} ;;
      *) echo "::error::unknown Doppler project in $file"; return 1 ;;
    esac
    [ -n "$token" ] || { echo "::error::no CI token for $project"; return 1; }
    if [ -z "${cache[$project]:-}" ]; then
      cache[$project]=$(tf_doppler_secrets "$token") || { echo "::error::could not read $project"; return 1; }
    fi
    # A missing, non-string, empty or whitespace-only value all fail: an empty
    # DNS_UPDATE_KEY* would otherwise make the dns provider run unsigned. The
    # message names the key and project (not secret), never a value.
    value=$(jq -er --arg k "$key" '.[$k] | strings | select(test("[^[:space:]]"))' <<<"${cache[$project]}" 2>/dev/null) \
      || { echo "::error::Doppler key $key in $project (the config its CI token reads) is missing or empty"; return 1; }
    tf_mask_value "$value"
    export "$name=$value"
    TF_PROVIDER_ENV_NAMES+=("$name")
  done <<<"$rows"
  return 0
}

# tf_routeros_guard needs-guard JSON GUARD_FILE | new-run |
# arm DIR [DEADLINE_FILE] | disarm DIR: runs routeros-guard.py (next to this
# file) with `python3 -I`. arm and disarm need ROUTEROS_GUARD_RUN exported (an
# id from new-run, the same for both).
# Returns the script's exit code. For needs-guard that is 10 ONLY for a plan
# with provably no router change ("skip"), 2 for a refusal (a router change on
# an alias the guard file doesn't list: stop), and anything else is "guard":
# 0 normally, and a crash, an import failure or no python3 at all also count
# (Python's own exit code for an uncaught exception is 1, so only a dedicated
# code can mean "no guard"). No python3 for arm or disarm is 127.
tf_routeros_guard() {
  local rc=0 script
  script="$(dirname "${BASH_SOURCE[0]}")/routeros-guard.py"
  if ! command -v python3 >/dev/null 2>&1; then
    echo "::error::no python3 for routeros-guard.py"
    if [ "$1" = needs-guard ]; then return 0; fi
    return 127
  fi
  python3 -I "$script" "$@" || rc=$?
  return "$rc"
}

# tf_routeros_deadline_ok FILE: true when the epoch second in FILE (written by
# `routeros-guard.py arm`: when the earliest revert fires) is at least 7
# minutes away, so the apply has time to finish and disarm. A missing or
# unreadable file is false.
tf_routeros_deadline_ok() {
  local deadline
  deadline=$(cat "$1" 2>/dev/null) || return 1
  [[ $deadline =~ ^[0-9]+$ ]] || return 1
  [ $((deadline - $(date +%s))) -ge 420 ]
}

# tf_excludes: fill the EXCLUDES array from ci-plan-exclude.txt in the current
# directory (one resource address per line, # comments). Their dependents are
# skipped too, so the plan is partial.
tf_excludes() {
  EXCLUDES=()
  [ -f ci-plan-exclude.txt ] || return 0
  local addr
  while IFS= read -r addr || [ -n "$addr" ]; do
    addr=${addr%%#*}
    addr=$(sed -E 's/^[[:space:]]+|[[:space:]]+$//g' <<<"$addr")
    if [ -n "$addr" ]; then EXCLUDES+=("-exclude=$addr"); fi
  done < ci-plan-exclude.txt
  return 0
}

# tf_summary_headers LOG: only the "# <type.name> will be <action>" headers.
# for_each keys and indexes become [...] first, so no key value reaches a
# public place; everything else in the plan is dropped. The one exception is
# mini-services' clients, keyed by app names that are already public in this
# repo, so an approver can see which client a delete is for; likewise the VM
# names in proxmox's vms.tf.
tf_summary_headers() {
  sed -E \
    -e 's/(pocketid_client\.(this|infra)|doppler_secret\.infra_client|terraform_data\.infra_mode|proxmox_virtual_environment_vm\.vm)\["([a-z0-9-]+)"\]/\1<\3>/g' \
    -e 's/\[[^]]*\]/[…]/g' \
    -e 's/(pocketid_client\.(this|infra)|doppler_secret\.infra_client|terraform_data\.infra_mode|proxmox_virtual_environment_vm\.vm)<([a-z0-9-]+)>/\1["\3"]/g' "$1" \
    | grep -E '^  # [^ ]+ (will|must|has) ' || true
}

# tf_summary_totals LOG: the Plan: line (any mix of import, add, change,
# destroy and forget), "No changes." and an outputs-only change.
tf_summary_totals() {
  grep -oE '^(Plan: .*\.$|No changes\.|Changes to Outputs:)' "$1" || true
}

# tf_list ARRAY ARGS...: fill ARRAY with `terramate list --run-order ARGS`, one
# stack path per element, in run order (terramate's default is path order). A
# failing list is an error, never an empty list. Run from terraform/.
tf_list() {
  local -n _tf_out=$1
  shift
  local raw
  raw=$(terramate list --run-order "$@") || { echo "::error::terramate list failed"; return 1; }
  _tf_out=()
  if [ -n "$raw" ]; then mapfile -t _tf_out <<<"$raw"; fi
  return 0
}

# tf_infra_changed ARRAY BASE_REF: Terramate's `watch` takes no globs (checked
# on 0.17.4), so it can't mark clusters/mini-services changed when a
# cluster-apps/mini/**/infra.yaml is added, changed or deleted. This does:
# if such a file differs from BASE_REF, it appends the stack to ARRAY, unless
# it's already there or is tagged laptop-only or ci-skip. Run from terraform/.
tf_infra_changed() {
  local -n _tf_arr=$1
  local base=$2 stack=stacks/clusters/mini-services diff plannable
  diff=$(git diff --name-only "$base"...HEAD -- ':(top,glob)cluster-apps/mini/**/infra.yaml') \
    || { echo "::error::git diff failed"; return 1; }
  if [ -z "$diff" ]; then return 0; fi
  local s
  for s in "${_tf_arr[@]}"; do
    if [ "$s" = "$stack" ]; then return 0; fi
  done
  tf_list plannable --no-tags laptop-only,ci-skip || return 1
  for s in "${plannable[@]}"; do
    if [ "$s" = "$stack" ]; then _tf_arr+=("$stack"); fi
  done
  return 0
}

# tf_gh_api PATH: GET a GitHub API path of this repo with GITHUB_TOKEN.
tf_gh_api() {
  curl -fsS --max-time 30 --retry 3 -K - \
    -H "Accept: application/vnd.github+json" \
    "https://api.github.com/repos/${GITHUB_REPOSITORY}/$1" \
    <<<"header = \"Authorization: Bearer ${GITHUB_TOKEN}\"" 2>/dev/null
}

# tf_pending_applies ARRAY: fill ARRAY with the stacks whose merged change is
# not live yet because a terraform-apply run is waiting, queued or running.
# The drift job doesn't call those drift (the tofu-apply-approval check covers
# a long wait). Run from terraform/, in a full clone. For each unfinished run:
#   - planned already (announce finished): the stacks whose apply job hasn't
#     finished, and no others. Only for 48 hours: past that the stack counts as
#     drift again, even if a queued run changes it too. That is the backstop if the tofu-apply-approval check never got its /start.
#   - not planned yet (queued behind another run): the stacks changed since the
#     run before it. Cancelled runs are skipped when looking for that one:
#     GitHub cancels a queued run when a newer one replaces it, so its changes
#     are still pending.
# A rejected or failed apply is finished, so its stack is NOT pending. Any API
# or git failure returns 1 with ARRAY empty: the caller then reports all drift.
tf_pending_applies() {
  local -n _tf_pending=$1
  local runs active id jobs planned names base=""
  local -a found=() changed=() old=()
  _tf_pending=()
  runs=$(tf_gh_api "actions/workflows/terraform-apply.yaml/runs?branch=main&per_page=50" \
    | jq -ce '[.workflow_runs[] | {id, n: .run_number, status, conclusion, sha: .head_sha}] | sort_by(.n)' 2>/dev/null) || return 1
  active=$(jq -r '.[] | select(.status != "completed") | .id' <<<"$runs") || return 1
  for id in $active; do
    jobs=$(tf_gh_api "actions/runs/$id/jobs?per_page=100" | jq -ce '.jobs | arrays' 2>/dev/null) || return 1
    planned=$(jq -r 'any(.[]; .name == "Announce on the PR" and .status == "completed")' <<<"$jobs") || return 1
    if [ "$planned" = true ]; then
      # "new STACK" or "old STACK" (waiting for over 48 hours).
      names=$(jq -r '.[] | select(.status != "completed" and (.name | startswith("Apply stacks/")))
        | (if (.created_at | fromdateiso8601) > (now - 172800) then "new " else "old " end)
          + (.name | ltrimstr("Apply "))' <<<"$jobs" 2>/dev/null) || return 1
      mapfile -t -O "${#found[@]}" found < <(sed -n 's/^new //p' <<<"$names")
      mapfile -t -O "${#old[@]}" old < <(sed -n 's/^old //p' <<<"$names")
    elif [ -z "$base" ]; then
      # The oldest unplanned run: its diff up to HEAD covers the later ones.
      base=$(jq -er --argjson id "$id" '(.[] | select(.id == $id).n) as $n
        | [.[] | select(.n < $n and .conclusion != "cancelled")] | last | .sha' <<<"$runs" 2>/dev/null) || return 1
      git cat-file -e "${base}^{commit}" 2>/dev/null || return 1
      tf_list changed --changed --tags ci-apply --no-tags laptop-only,ci-skip --git-change-base "$base" || return 1
      tf_infra_changed changed "$base" || return 1
      found+=("${changed[@]}")
    fi
  done
  if [ ${#found[@]} -gt 0 ]; then
    mapfile -t _tf_pending < <(comm -23 <(printf '%s\n' "${found[@]}" | sort -u) <(printf '%s\n' "${old[@]}" | sort -u))
  fi
  return 0
}

# tf_healthchecks_ping TOKEN KEY SUFFIX [BODY]: ping the healthchecks.io check
# whose URL is KEY in k8s-at-home/min-ci. TOKEN is the tf-at-home/ci token; the
# read-only min-ci token is in that config. SUFFIX is "", /start or /fail; BODY
# is public text kept with the ping. The URL is masked, and goes through curl's
# config on stdin, not argv.
tf_healthchecks_ping() {
  local token=$1 key=$2 suffix=$3 body=${4:-} min_ci url
  min_ci=$(tf_doppler_secrets "$token" | tf_get '.DOPPLER_MINI_CI_WRITE_TOKEN') \
    || { echo "::error::could not read the min-ci token from Doppler"; return 1; }
  echo "::add-mask::$min_ci"
  url=$(tf_doppler_secrets "$min_ci" | tf_get ".$key") \
    || { echo "::error::could not read the healthchecks ping URL from Doppler ($key)"; return 1; }
  echo "::add-mask::$url"
  if ! curl -fsS -m 15 --retry 3 -o /dev/null --data-raw "$body" -K - <<<"url = \"${url}${suffix}\"" 2>/dev/null; then
    echo "::error::healthchecks ping failed"
    return 1
  fi
  echo "Pinged healthchecks (${suffix:-success})."
}

# tf_before_known BEFORE: true when BEFORE (the push's previous commit) is a
# commit in this clone. Empty (workflow_dispatch), all zeros (a new branch) or
# missing from the clone (force-push) is unknown, and callers gate.
tf_before_known() {
  local before=${1:-}
  [ -n "$before" ] && ! [[ $before =~ ^0+$ ]] && git cat-file -e "${before}^{commit}" 2>/dev/null
}

# tf_changed_stacks ARRAY BEFORE: run from terraform/, inside the clone, before
# any untracked file appears in a stack directory (Terramate counts
# uncommitted and untracked files as changes; ignored ones such as .terraform/
# don't). Fills ARRAY with the stacks the pushed range BEFORE..HEAD changed and
# returns 0, or returns 2 (ARRAY empty) when that couldn't be decided.
# Changed means Terramate lists the stack (its files, its local modules and
# its `watch` list) or tf_infra_changed adds it (an infra.yaml, which `watch`
# can't express). Documentation doesn't count: Terramate is asked against a
# base that already has HEAD's *.md files (a throwaway commit object: BEFORE's
# tree with every .md file the range changed set to HEAD's version, or
# removed), so a README or MIGRATION edit alone changes no stack and can't
# un-gate drift. Any other file does: a .tf file, a watched file (an
# inventory/hosts.yaml edit changes dns, clusters/mini, truenas and proxmox),
# a generated file (a terramate.tm.hcl change that regenerates every stack's
# files changes them all). Undecided: BEFORE unknown (tf_before_known: every
# stack in a workflow_dispatch), BEFORE not an ancestor of HEAD (a force-push:
# the range would not be what was merged, and tf_infra_changed's three-dot
# diff would start at the merge base), or any terramate or git failure.
tf_changed_stacks() {
  local -n _tf_cs=$1
  local before=${2:-} base top raw f entry tmpd tree
  local -a md=()
  _tf_cs=()
  tf_before_known "$before" || return 2
  git merge-base --is-ancestor "$before" HEAD 2>/dev/null || return 2
  top=$(git rev-parse --show-toplevel 2>/dev/null) || return 2
  raw=$(git -C "$top" -c core.quotePath=false diff --name-only --no-renames "$before" HEAD -- ':(glob)**/*.md' 2>/dev/null) || return 2
  if [ -n "$raw" ]; then mapfile -t md <<<"$raw"; fi
  base=$before
  if [ ${#md[@]} -gt 0 ]; then
    tmpd=$(mktemp -d) || return 2
    for f in "${md[@]}"; do
      # A quoted name (a newline or quote in it) can't be handled line by line.
      if [[ $f == \"* ]]; then rm -rf "$tmpd"; return 2; fi
      entry=$(git -C "$top" --literal-pathspecs ls-tree HEAD -- "$f" 2>/dev/null) || { rm -rf "$tmpd"; return 2; }
      if [ -n "$entry" ]; then printf '%s\n' "$entry"; else printf '0 %s\t%s\n' 0000000000000000000000000000000000000000 "$f"; fi
    done >"$tmpd/entries"
    if ! GIT_INDEX_FILE=$tmpd/index git -C "$top" read-tree "$before" 2>/dev/null \
      || ! GIT_INDEX_FILE=$tmpd/index git -C "$top" update-index --index-info <"$tmpd/entries" 2>/dev/null \
      || ! tree=$(GIT_INDEX_FILE=$tmpd/index git -C "$top" write-tree 2>/dev/null) \
      || ! base=$(git -C "$top" -c user.name=tf-ci -c user.email=tf-ci@localhost commit-tree --no-gpg-sign "$tree" -p "$before" -m "tf-ci: $before with HEAD's .md files" 2>/dev/null); then
      rm -rf "$tmpd"
      return 2
    fi
    rm -rf "$tmpd"
  fi
  tf_list _tf_cs --changed --git-change-base "$base" || { _tf_cs=(); return 2; }
  tf_infra_changed _tf_cs "$before" || { _tf_cs=(); return 2; }
  return 0
}

# tf_in_list WORD LIST...: true when WORD is one of LIST.
tf_in_list() {
  local w=$1 s
  shift
  for s in "$@"; do
    if [ "$s" = "$w" ]; then return 0; fi
  done
  return 1
}

# tf_stack_changed STACK BEFORE: tf_changed_stacks for one stack (same rules,
# same caveat about untracked files). Returns 0 when the pushed range
# BEFORE..HEAD changed STACK, 1 when it provably did not, 2 when that couldn't
# be decided. Callers gate on 1 and 2 for any plan with changes: those changes
# didn't come from this merge. The apply job's re-check calls this;
# tf-apply-plan.sh calls tf_changed_stacks once instead. An outputs-only plan
# (no Plan: line) counts as having changes and gates too: the simple rule
# fails closed, and since only curt has outputs (resource IDs) it costs at
# most a rare approval.
tf_stack_changed() {
  local stack=$1
  local -a _tf_sc=()
  tf_changed_stacks _tf_sc "${2:-}" || return 2
  tf_in_list "$stack" "${_tf_sc[@]}"
}

# tf_stack_changed_reason RC: the approval reason for tf_stack_changed's 1 or
# 2 (public text, no values). GitHub keeps only the newest pending run, so a
# replaced run's changes, the next push after a failed plan or apply (a rerun
# keeps its range), or a rejected approval also land outside the new range and
# wait for approval this way.
tf_stack_changed_reason() {
  local what="changes not from this merge (NetBox, drift, or an earlier merge that wasn't applied)"
  if [ "$1" -eq 1 ]; then
    echo "$what"
  else
    echo "could not tell whether this push changed the stack (manual run, force-push, or a terramate or git failure), so treated as $what"
  fi
}

# tf_stack_gated STACK BEFORE: run from terraform/, inside the clone. Returns
# 0 when STACK must wait for approval for ANY change (the plan gate alone would
# let an update through), 1 when it need not, 2 when that couldn't be decided;
# callers treat 2 as gated (fail closed). Gated means: the `ci-apply-gated` tag
# at HEAD (Terramate) or at BEFORE (the push's previous commit, read from the
# stack file), OR the stack gets the Proxmox credential (a `hosts-at-home` row
# in its generated _provider_env.json; an unreadable file is gated). The second
# rule protects the credential and means dropping the tag doesn't ungate such
# a stack, even in a run that was skipped or rejected. BEFORE empty, all zeros or not in the clone (manual dispatch,
# force-push) is unknown, hence gated. A stack that did not exist at BEFORE
# has no tag there.
tf_stack_gated() {
  local stack=$1 before=${2:-} tagged s
  tf_list tagged --tags ci-apply-gated 2>/dev/null || return 2
  for s in "${tagged[@]}"; do
    if [ "$s" = "$stack" ]; then return 0; fi
  done
  local uses_hosts
  uses_hosts=$(jq -r 'if type == "array" and all(.[]; (.project | type) == "string")
    then any(.[]; .project == "hosts-at-home") else error end' "$stack/_provider_env.json" 2>/dev/null) || return 0
  if [ "$uses_hosts" != false ]; then return 0; fi
  tf_before_known "$before" || return 0
  if git cat-file -e "${before}:terraform/${stack}/stack.tm.hcl" 2>/dev/null; then
    # Any mention of the tag counts: over-gating is the safe direction.
    if git show "${before}:terraform/${stack}/stack.tm.hcl" 2>/dev/null | grep -q '"ci-apply-gated"'; then
      return 0
    fi
  fi
  return 1
}

# The runner's own VM in the proxmox stack's plan JSON. CI never applies a
# change to it: that would reboot the VM running the apply.
TF_RUNNER_ADDRESS='proxmox_virtual_environment_vm.vm["runner"]'

# tf_plan_touches_runner JSON: returns 0 when the plan (`tofu show -json`)
# changes the runner's VM in any way (any action other than no-op and read, or
# a non-no-op move from or to its address, or a VM named "runner" under any
# address), or cannot be read (fail closed); 1 when it provably does not.
tf_plan_touches_runner() {
  local out
  out=$(jq -r --arg a "$TF_RUNNER_ADDRESS" 'if (type == "object") and ((.resource_changes // []) | type) == "array"
    then [(.resource_changes // [])[]
      | select(.address == $a or .previous_address == $a
          or (.type == "proxmox_virtual_environment_vm"
              and (.change.before.name? == "runner" or .change.after.name? == "runner")))
      | select(((.change.actions // ["unknown"]) - ["no-op", "read"] | length) > 0
          or .previous_address == $a or .address != $a)] | length
    else error end' "$1" 2>/dev/null) || return 0
  [[ $out =~ ^[0-9]+$ ]] || return 0
  [ "$out" -gt 0 ]
}

# tf_summary_hash LOG: a hash of the summary lines. The apply workflow compares
# the hash of the plan that was shown with the one it is about to apply.
tf_summary_hash() {
  { tf_summary_headers "$1"; tf_summary_totals "$1"; } | sha256sum | cut -d' ' -f1
}

# tf_plan_gate JSON LOG: decide whether a stack's apply needs approval. JSON is
# `tofu show -json` of the saved plan, LOG the text plan. Prints a short
# reason (counts only, never values) and returns 0 when the apply is GATED, 1
# when it may run straight away. Gated means the plan destroys, replaces
# (create-then-destroy and destroy-then-create both carry "delete") or forgets
# anything, or creates a resource of a type in TF_GATE_ON_CREATE. Fail closed: a missing or unparsable JSON, or a text plan whose
# totals show a destroy or forget the JSON missed, is gated.
# Resource types whose create needs approval, because a create can do harm an
# update can't: truenas_cloud_sync would be a new task with no Remote
# Encryption (the provider can't set it; stacks/truenas/cloud_sync.tf), pushing
# the pool to B2 in the clear.
TF_GATE_ON_CREATE='["truenas_cloud_sync"]'

tf_plan_gate() {
  local json=$1 log=$2 counts del forget created adds totals tdel tforget tadd
  # Allowlist: every change must carry an actions array made only of known
  # actions; anything else (missing change or actions, unknown or
  # differently-cased action) is an error, hence gated.
  counts=$(jq -r --argjson gated "$TF_GATE_ON_CREATE" 'if (type == "object") and (.format_version | type) == "string"
      and ((.resource_changes // []) | type) == "array"
    then (.resource_changes // []) as $rc
      | if all($rc[]; (.change | type) == "object" and (.change.actions | type) == "array"
          and (.change.actions | length) > 0
          and all(.change.actions[]; IN("no-op", "create", "read", "update", "delete", "forget"))
          and ((.change.actions | index("create")) == null or (.type | type) == "string"))
        then "\([$rc[] | select(.change.actions | index("delete"))] | length) \([$rc[] | select(.change.actions | index("forget"))] | length) \([$rc[] | select((.change.actions | index("create")) and (.type as $t | $gated | index($t)))] | length) \([$rc[] | select(.change.actions | index("create"))] | length)"
        else error end
    else error end' "$json" 2>/dev/null) || counts=""
  if ! [[ $counts =~ ^[0-9]+\ [0-9]+\ [0-9]+\ [0-9]+$ ]]; then
    echo "could not read the plan to check it for destroys, replaces and forgets"
    return 0
  fi
  read -r del forget created adds <<<"$counts"
  if [ "$created" -gt 0 ]; then
    echo "plan creates $created resource(s) whose create needs approval (TF_GATE_ON_CREATE)"
    return 0
  fi
  totals=$(tf_summary_totals "$log")
  # Exactly one well-formed Plan: line, or none (no changes, outputs only).
  # More than one, or one we cannot parse, is gated.
  if [ "$(grep -c '^Plan: ' <<<"$totals" || true)" -gt 1 ] \
    || { grep -q '^Plan: ' <<<"$totals" && ! grep -qE '^Plan: [0-9]+ to [a-z]+(, [0-9]+ to [a-z]+)*\.$' <<<"$totals"; }; then
    echo "could not read the plan totals to check them for destroys and forgets"
    return 0
  fi
  tdel=$(grep -oE '[0-9]+ to destroy' <<<"$totals" | grep -oE '^[0-9]+' || true)
  tforget=$(grep -oE '[0-9]+ to forget' <<<"$totals" | grep -oE '^[0-9]+' || true)
  tadd=$(grep -oE '[0-9]+ to add' <<<"$totals" | grep -oE '^[0-9]+' || true)
  # Creates are only typed in the JSON, so text showing more adds than the
  # JSON has creates means the JSON can't be trusted to rule out a gated one.
  if [ "${tadd:-0}" -gt "$adds" ]; then
    echo "could not match the plan's adds to its JSON to check them for gated creates"
    return 0
  fi
  if [ "${tdel:-0}" -gt "$del" ]; then del=$tdel; fi
  if [ "${tforget:-0}" -gt "$forget" ]; then forget=$tforget; fi
  if [ "$del" -gt 0 ] || [ "$forget" -gt 0 ]; then
    echo "plan has $del to destroy or replace and $forget to forget"
    return 0
  fi
  return 1
}

# tf_summary_block STACK LOG: the markdown for one stack (EXCLUDES must be set
# by tf_excludes for the same stack).
tf_summary_block() {
  local headers totals
  headers=$(tf_summary_headers "$2")
  totals=$(tf_summary_totals "$2")
  printf '\n#### `%s`\n\n' "$1"
  if [ -n "$headers" ]; then
    printf '```\n%s\n```\n\n' "$headers"
  fi
  printf '%s\n' "${totals:-Plan finished, no summary line found.}"
  if [ ${#EXCLUDES[@]} -gt 0 ]; then
    printf '\n> [!WARNING]\n> **PARTIAL PLAN: %d address(es) excluded.** Check any change to ci-plan-exclude.txt in this PR.\n' "${#EXCLUDES[@]}"
    printf '\nNot planned in CI (ci-plan-exclude.txt, and anything depending on them): %s. Plan these from the laptop.\n' \
      "$(printf '`%s` ' "${EXCLUDES[@]#-exclude=}")"
  fi
}

# tf_comment_line STACK STATUS DETAIL [ENVIRONMENT]: one markdown list line for
# the terraform-apply PR comment. STATUS is a short word ("waiting", "applying",
# "applied", "failed", "refused", "no changes"). DETAIL is counts or a generic
# reason, never plan content; it is flattened to one line. Links the run and,
# given an ENVIRONMENT, its deployments page. Reads GITHUB_SERVER_URL,
# GITHUB_REPOSITORY and GITHUB_RUN_ID.
tf_comment_line() {
  local stack=$1 status=$2 detail=${3:-} env=${4:-}
  local base="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-}"
  local links="[run](${base}/actions/runs/${GITHUB_RUN_ID:-0})"
  detail=$(tr '\r\n' '  ' <<<"$detail" | sed -E 's/^ +| +$//g')
  if [ -n "$env" ]; then links="[deployments](${base}/deployments/${env}), ${links}"; fi
  printf -- '- `%s`: **%s**%s (%s)\n' "$stack" "$status" "${detail:+ $detail}" "$links"
}
