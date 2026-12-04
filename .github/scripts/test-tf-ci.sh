#!/usr/bin/env bash
# Tests for the summary helpers in tf-ci.sh. Run: .github/scripts/test-tf-ci.sh
# The summary and its hash are what an approver sees and what the apply job
# compares, so every kind of plan line must show up in both.
set -uo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$here/tf-ci.sh"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fails=0

check() { # NAME CONDITION-RESULT
  if [ "$2" = ok ]; then echo "ok   $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi
}

log=$tmp/plan.log
cat >"$log" <<'LOG'
OpenTofu will perform the following actions:

  # aws_thing.created will be created
  + resource "aws_thing" "created" {
      # (known after apply)
    }

  # aws_thing.updated will be updated in-place
  # aws_thing.destroyed will be destroyed
  # aws_thing.replaced must be replaced
  # data.x.read will be read during apply
  # aws_thing.imported["secret key"] will be imported
  # aws_thing.gone will be removed from the OpenTofu state
  # pocketid_client.infra["my-app"] will be destroyed
  # pocketid_client.infra["Secret_key"] will be destroyed
  # doppler_secret.other["hidden-key"] will be destroyed
  # aws_thing.old has moved to aws_thing.new["other key"]
  # aws_thing.removed will no longer be managed by OpenTofu, but will not be destroyed

Plan: 1 to import, 2 to add, 1 to change, 1 to destroy, 1 to forget.
LOG

headers=$(tf_summary_headers "$log")
for want in "will be created" "will be updated in-place" "will be destroyed" "must be replaced" \
  "will be read during apply" "will be imported" "will be removed from the OpenTofu state" \
  "has moved to" "will no longer be managed"; do
  if grep -qF "$want" <<<"$headers"; then check "header: $want" ok; else check "header: $want" no; fi
done
if grep -qF 'secret key' <<<"$headers"; then check "keys are redacted" no; else check "keys are redacted" ok; fi
if grep -qF 'pocketid_client.infra["my-app"] will be destroyed' <<<"$headers"; then check "client app names show" ok; else check "client app names show" no; fi
if grep -qE 'Secret_key|hidden-key|other key' <<<"$headers"; then check "other keys stay redacted" no; else check "other keys stay redacted" ok; fi
if [ "$(tf_summary_totals "$log")" = "Plan: 1 to import, 2 to add, 1 to change, 1 to destroy, 1 to forget." ]; then
  check "totals with import and forget" ok
else check "totals with import and forget" no; fi

printf 'Plan: 1 to add, 0 to change, 0 to destroy.\n' >"$tmp/a.log"
printf 'No changes. Your infrastructure matches the configuration.\n' >"$tmp/b.log"
printf 'Changes to Outputs:\n  + x = 1\n' >"$tmp/c.log"
if [ "$(tf_summary_totals "$tmp/a.log")" = "Plan: 1 to add, 0 to change, 0 to destroy." ]; then check "totals: plain plan" ok; else check "totals: plain plan" no; fi
if [ "$(tf_summary_totals "$tmp/b.log")" = "No changes." ]; then check "totals: no changes" ok; else check "totals: no changes" no; fi
if [ "$(tf_summary_totals "$tmp/c.log")" = "Changes to Outputs:" ]; then check "totals: outputs only" ok; else check "totals: outputs only" no; fi

# The hash must change when a header or the totals change, and a plan with
# changes must never hash like an empty one.
empty=$(: | sha256sum | cut -d' ' -f1)
h1=$(tf_summary_hash "$log")
sed 's/will be imported/will be created/' "$log" >"$tmp/d.log"
sed 's/1 to forget/0 to forget/' "$log" >"$tmp/e.log"
if [ "$h1" != "$empty" ]; then check "hash of a real plan is not the empty hash" ok; else check "hash of a real plan is not the empty hash" no; fi
if [ "$h1" != "$(tf_summary_hash "$tmp/d.log")" ]; then check "hash covers headers" ok; else check "hash covers headers" no; fi
if [ "$h1" != "$(tf_summary_hash "$tmp/e.log")" ]; then check "hash covers totals" ok; else check "hash covers totals" no; fi

# tf_export_provider_env: only the listed keys, per project token, masked.
tf_doppler_secrets() { # stub: the config each token is scoped to
  case $1 in
    tf-tok) echo '{"A_KEY":"aval","OTHER":"nope"}' ;;
    hosts-tok) echo '{"H_KEY":"hval"}' ;;
    *) return 1 ;;
  esac
}
mkdir "$tmp/stack"
printf '[{"env":"A_ENV","project":"tf-at-home","key":"A_KEY"},{"env":"H_ENV","project":"hosts-at-home","key":"H_KEY"}]\n' >"$tmp/stack/_provider_env.json"
(
  cd "$tmp/stack" || exit 1
  export DOPPLER_TOKEN=tf-tok TF_CI_HOSTS_TOKEN=hosts-tok
  tf_export_provider_env >"$tmp/mask.out"
  [ "$A_ENV" = aval ] && [ "$H_ENV" = hval ] && [ -z "${OTHER:-}" ] || exit 1
  grep -q '::add-mask::aval' "$tmp/mask.out" && grep -q '::add-mask::hval' "$tmp/mask.out" || exit 2
  printf '[]\n' >_provider_env.json
  tf_export_provider_env >/dev/null
  [ -z "${A_ENV:-}" ] || exit 3
  printf '[{"env":"X","project":"tf-at-home","key":"MISSING"}]\n' >_provider_env.json
  ! tf_export_provider_env >/dev/null || exit 4
  # A key with jq metacharacters is looked up literally, not spliced in.
  printf '[{"env":"Q","project":"tf-at-home","key":"A_KEY\\"] | error"}]\n' >_provider_env.json
  ! tf_export_provider_env >/dev/null || exit 5
  # Malformed mapping: fail closed, export nothing.
  printf 'not json' >_provider_env.json
  ! tf_export_provider_env >/dev/null || exit 6
  printf '{"env":"A"}' >_provider_env.json
  ! tf_export_provider_env >/dev/null || exit 7
  # Every line of a multi-line value is masked.
  tf_doppler_secrets() { echo '{"ML":"line1\nline2"}'; }
  printf '[{"env":"M","project":"tf-at-home","key":"ML"}]\n' >_provider_env.json
  tf_export_provider_env >"$tmp/mask2.out" || exit 8
  grep -q '::add-mask::line1' "$tmp/mask2.out" && grep -q '::add-mask::line2' "$tmp/mask2.out" || exit 9
)
rc=$?
if [ $rc -eq 0 ]; then check "provider env: exports, masks, unsets, fails closed" ok; else check "provider env (rc=$rc)" no; fi

# tf_plan_gate: destroys, replaces and forgets need approval; the rest do not.
# Fixtures are minimal `tofu show -json` documents.
gate() { # NAME EXPECT(gated|ungated) JSON [TEXT-TOTALS]
  printf '%s' "$3" >"$tmp/gate.json"
  printf '%s\n' "${4:-Plan: 1 to add, 0 to change, 0 to destroy.}" >"$tmp/gate.log"
  local got=ungated reason
  reason=$(tf_plan_gate "$tmp/gate.json" "$tmp/gate.log") && got=gated
  if [ "$got" = "$2" ] && { [ "$got" = ungated ] || [ -n "$reason" ]; }; then check "gate: $1" ok; else check "gate: $1 (got $got)" no; fi
}
rc_json() { printf '{"format_version":"1.2","resource_changes":[{"address":"a.b","type":"a","change":{"actions":%s}}]}' "$1"; }
cs_json() { printf '{"format_version":"1.2","resource_changes":[{"address":"truenas_cloud_sync.x","type":"truenas_cloud_sync","change":{"actions":%s}}]}' "$1"; }
gate "add only" ungated "$(rc_json '["create"]')"
gate "update" ungated "$(rc_json '["update"]')" "Plan: 0 to add, 1 to change, 0 to destroy."
gate "no-op and read" ungated "$(rc_json '["no-op"]')" "No changes. Your infrastructure matches the configuration."
gate "empty plan" ungated '{"format_version":"1.2"}' "Changes to Outputs:"
gate "delete" gated "$(rc_json '["delete"]')"
gate "replace (delete then create)" gated "$(rc_json '["delete","create"]')"
gate "replace (create then delete)" gated "$(rc_json '["create","delete"]')"
gate "forget" gated "$(rc_json '["forget"]')"
gate "unparsable" gated 'not json'
gate "empty file" gated ''
gate "no format_version" gated '{"resource_changes":[]}'
gate "resource_changes wrong type" gated '{"format_version":"1.2","resource_changes":"x"}'
gate "text shows a destroy the JSON missed" gated "$(rc_json '["create"]')" "Plan: 1 to add, 0 to change, 1 to destroy."
gate "text shows a forget the JSON missed" gated "$(rc_json '["create"]')" "Plan: 1 to add, 0 to change, 0 to destroy, 1 to forget."
gate "missing change" gated '{"format_version":"1.2","resource_changes":[{"address":"a.b"}]}'
gate "missing actions" gated '{"format_version":"1.2","resource_changes":[{"change":{}}]}'
gate "actions not an array" gated '{"format_version":"1.2","resource_changes":[{"change":{"actions":"delete"}}]}'
gate "empty actions" gated "$(rc_json '[]')"
gate "unknown action" gated "$(rc_json '["obliterate"]')"
gate "differently-cased action" gated "$(rc_json '["Delete"]')"
gate "mixed read and delete" gated "$(rc_json '["read","delete"]')"
gate "deposed delete" gated '{"format_version":"1.2","resource_changes":[{"address":"a.b","deposed":"abc","change":{"actions":["delete"]}}]}'
gate "multiple totals lines" gated "$(rc_json '["create"]')" "$(printf 'Plan: 1 to add, 0 to change, 0 to destroy.\nPlan: 0 to add, 0 to change, 0 to destroy.')"
gate "unparsable totals line" gated "$(rc_json '["create"]')" "Plan: lots to add."
gate "nonexistent JSON file" gated ""
gate "create of a TF_GATE_ON_CREATE type" gated "$(cs_json '["create"]')"
gate "update of a TF_GATE_ON_CREATE type" ungated "$(cs_json '["update"]')" "Plan: 0 to add, 1 to change, 0 to destroy."
gate "import-only (no-op) of a TF_GATE_ON_CREATE type" ungated "$(cs_json '["no-op"]')" "Plan: 1 to import, 0 to add, 0 to change, 0 to destroy."
gate "create with no type" gated '{"format_version":"1.2","resource_changes":[{"address":"a.b","change":{"actions":["create"]}}]}'
gate "create with a non-string type" gated '{"format_version":"1.2","resource_changes":[{"address":"a.b","type":1,"change":{"actions":["create"]}}]}'
gate "text shows more adds than the JSON's creates" gated "$(rc_json '["update"]')" "Plan: 1 to add, 1 to change, 0 to destroy."
rm -f "$tmp/gate.json"
if tf_plan_gate "$tmp/none.json" "$tmp/gate.log" >/dev/null; then check "gate: nonexistent file path" ok; else check "gate: nonexistent file path" no; fi
rc_json '["delete","create"]' >"$tmp/gate.json"
printf 'Plan: 1 to add, 0 to change, 1 to destroy.\n' >"$tmp/gate.log"
reason=$(tf_plan_gate "$tmp/gate.json" "$tmp/gate.log")
if [ "$reason" = "plan has 1 to destroy or replace and 0 to forget" ]; then check "gate: reason has counts only" ok; else check "gate: reason has counts only" no; fi

# tf_comment_line: one line per stack, links, no newlines from the detail.
export GITHUB_SERVER_URL=https://github.com GITHUB_REPOSITORY=o/r GITHUB_RUN_ID=42
line=$(tf_comment_line dns waiting "plan has 1 to destroy or replace and 0 to forget" tofu-apply-gated)
want='- `dns`: **waiting** plan has 1 to destroy or replace and 0 to forget ([deployments](https://github.com/o/r/deployments/tofu-apply-gated), [run](https://github.com/o/r/actions/runs/42))'
if [ "$line" = "$want" ]; then check "comment line: with environment" ok; else check "comment line: with environment" no; fi
line=$(tf_comment_line dns "no changes")
if [ "$line" = '- `dns`: **no changes** ([run](https://github.com/o/r/actions/runs/42))' ]; then check "comment line: no detail, no env" ok; else check "comment line: no detail, no env" no; fi
line=$(tf_comment_line dns failed $'a\nb\n' tofu-apply)
if [ "$(wc -l <<<"$line")" -eq 1 ] && grep -qF '**failed** a b (' <<<"$line"; then check "comment line: detail flattened" ok; else check "comment line: detail flattened" no; fi

# tf_excludes: the last address counts even without a trailing newline.
mkdir "$tmp/excl"
printf '# comment\n\nfirst.addr\n  second.addr # trailing\nlast.addr' >"$tmp/excl/ci-plan-exclude.txt"
res=$(cd "$tmp/excl" && tf_excludes && printf '%s,' "${EXCLUDES[@]}")
if [ "$res" = "-exclude=first.addr,-exclude=second.addr,-exclude=last.addr," ]; then check "excludes: no trailing newline keeps last address" ok; else check "excludes: no trailing newline keeps last address" no; fi

# tf_infra_changed: terramate's watch takes no globs, so an added, changed or
# deleted infra.yaml must add the stack itself. terramate is stubbed to list the
# plannable stacks; a throwaway repo supplies the diffs.
terramate() { printf 'stacks/dns\nstacks/clusters/mini-services\n'; }
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE # set when this runs from a git hook
repo=$tmp/repo
mkdir -p "$repo/terraform" "$repo/cluster-apps/mini/default/app"
rg() { git -C "$repo" -c user.email=t@t -c user.name=t -c commit.gpgsign=false "$@" >/dev/null 2>&1; }
echo x >"$repo/terraform/f"
rg init -q -b main && rg add -A && rg commit -qm base && rg checkout -q -b pr
infra_case() { # NAME EXPECTED BASE [PRESET...]
  local name=$1 want=$2 base=$3 got
  shift 3
  got=$(cd "$repo/terraform" && arr=("$@") && tf_infra_changed arr "$base" && printf '%s,' "${arr[@]}")
  if [ "$got" = "$want" ]; then check "infra.yaml: $name" ok; else check "infra.yaml: $name" no; fi
}
infra_case "no infra.yaml change" "," main
echo "oidc: {}" >"$repo/cluster-apps/mini/default/app/infra.yaml"
rg add -A && rg commit -qm add
infra_case "added" "stacks/clusters/mini-services," main
infra_case "already listed, not doubled" "stacks/clusters/mini-services," main stacks/clusters/mini-services
rg checkout -q main && rg merge -q --ff-only pr && rg checkout -q -b pr2
rg rm -q cluster-apps/mini/default/app/infra.yaml && rg commit -qm del
infra_case "deleted" "stacks/clusters/mini-services," main
unset -f terramate

# tf_stack_gated: the ci-apply-gated tag or a ci-plan-exclude.txt means always
# gated (0); neither means not (1); a failing list means undecided (2).
TM_FAIL=0
terramate() {
  [ "$TM_FAIL" = 1 ] && return 1
  case "$*" in
    *"--tags ci-apply-gated"*) printf 'stacks/proxmox\n' ;;
    *"--changed"*) printf 'CHANGED:%s\n' "$*" ;;
    *) printf 'ALL:%s\n' "$*" ;;
  esac
}
gate_case() { # NAME EXPECTED-RC STACK
  local rc=0
  (cd "$tmp/tfd" && tf_stack_gated "$3") || rc=$?
  if [ "$rc" -eq "$2" ]; then check "stack gate: $1" ok; else check "stack gate: $1 (rc $rc)" no; fi
}
mkdir -p "$tmp/tfd/stacks/plain" "$tmp/tfd/stacks/excl"
: >"$tmp/tfd/stacks/excl/ci-plan-exclude.txt"
gate_case "tagged stack" 0 stacks/proxmox
gate_case "stack with ci-plan-exclude.txt" 0 stacks/excl
gate_case "plain stack" 1 stacks/plain
TM_FAIL=1
gate_case "failing list is undecided (callers gate)" 2 stacks/plain
TM_FAIL=0

# tf_stack_changed: a known BEFORE asks terramate for the changed stacks; an
# empty, all-zero or unknown BEFORE lists every plannable stack (fail closed).
before=$(git -C "$repo" rev-parse HEAD)
changed_case() { # NAME EXPECTED-PREFIX BEFORE
  local got
  got=$(cd "$repo/terraform" && tf_stack_changed arr "$3" && printf '%s' "${arr[@]}")
  if [[ $got == "$2"* ]]; then check "stack changed: $1" ok; else check "stack changed: $1 ($got)" no; fi
}
changed_case "known before" "CHANGED:list --run-order --changed --git-change-base $before" "$before"
changed_case "empty before" "ALL:list --run-order --no-tags laptop-only,ci-skip" ""
changed_case "all-zero before" "ALL:list --run-order --no-tags laptop-only,ci-skip" 0000000000000000000000000000000000000000
changed_case "unknown commit" "ALL:list --run-order --no-tags laptop-only,ci-skip" 1111111111111111111111111111111111111111
TM_FAIL=1
if (cd "$repo/terraform" && tf_stack_changed arr "$before") >/dev/null 2>&1; then check "stack changed: failing list is an error" no; else check "stack changed: failing list is an error" ok; fi
unset -f terramate rg

exit "$fails"
