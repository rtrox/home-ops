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
  # An empty or whitespace-only value fails like a missing one, naming the key
  # but never printing a value.
  tf_doppler_secrets() { echo '{"E_KEY":"","W_KEY":"  ","N_KEY":5,"S_KEY":"  a b  "}'; }
  for k in E_KEY W_KEY N_KEY; do
    printf '[{"env":"X","project":"tf-at-home","key":"%s"}]\n' "$k" >_provider_env.json
    ! tf_export_provider_env >"$tmp/empty.out" || exit 10
    grep -q "$k" "$tmp/empty.out" || exit 11
    ! grep -q add-mask "$tmp/empty.out" || exit 13
  done
  [ -z "${X:-}" ] || exit 12
  # A valid value with surrounding spaces is exported as is, not trimmed.
  printf '[{"env":"S","project":"tf-at-home","key":"S_KEY"}]\n' >_provider_env.json
  tf_export_provider_env >/dev/null || exit 14
  [ "$S" = "  a b  " ] || exit 15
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

# tf_export_apply_env: no file, nothing to do; with one, its keys are exported
# on top of the provider ones and unset with them for the next stack.
mkdir "$tmp/apply"
(
  cd "$tmp/apply" || exit 1
  export DOPPLER_TOKEN=tf-tok TF_CI_HOSTS_TOKEN=hosts-tok
  printf '[{"env":"A_ENV","project":"tf-at-home","key":"A_KEY"}]\n' >_provider_env.json
  tf_export_provider_env >/dev/null || exit 1
  tf_export_apply_env >/dev/null || exit 2
  [ -z "${W_ENV:-}" ] || exit 3
  tf_doppler_secrets() { echo '{"A_KEY":"aval","W_KEY":"wval-long-enough"}'; }
  printf '[{"env":"W_ENV","project":"tf-at-home","key":"W_KEY"}]\n' >_apply_env.json
  tf_export_apply_env >"$tmp/apply.out" || exit 4
  [ "$W_ENV" = wval-long-enough ] && [ "$A_ENV" = aval ] || exit 5
  grep -q '::add-mask::wval-long-enough' "$tmp/apply.out" || exit 6
  rm _apply_env.json
  tf_export_provider_env >/dev/null || exit 7
  [ -z "${W_ENV:-}" ] || exit 8
  printf '[{"env":"W_ENV","project":"tf-at-home","key":"MISSING"}]\n' >_apply_env.json
  ! tf_export_apply_env >/dev/null || exit 9
)
rc=$?
if [ $rc -eq 0 ]; then check "apply env: exported only when asked, unset with the rest" ok; else check "apply env (rc=$rc)" no; fi

# tf_routeros_guard needs-guard: 10 only for a plan with no router change, 2
# for a router change on an alias the guard file doesn't list, 0 (guard) for a
# router change and for anything unreadable or broken.
printf '{"format_version":"1.2","resource_changes":[{"address":"routeros_ip_address.x","type":"routeros_ip_address","provider_name":"registry.opentofu.org/terraform-routeros/routeros","change":{"actions":["update"]}}],"configuration":{"root_module":{"resources":[{"address":"routeros_ip_address.x","provider_config_key":"routeros.apartment"}]}}}' >"$tmp/rg1.json"
printf '{"format_version":"1.2","resource_changes":[{"type":"netbox_ip_address","provider_name":"registry.opentofu.org/e-breuninger/netbox","change":{"actions":["update"]}}]}' >"$tmp/rg2.json"
: >"$tmp/rg3.json"
sed 's/routeros\.apartment/routeros.house/' "$tmp/rg1.json" >"$tmp/rg4.json"
printf '\xff\xfe' >"$tmp/rg5.json"
printf '{"sites":{"apartment":{}}}' >"$tmp/rgg.json"
rgcode() { local rc=0; "$@" >/dev/null || rc=$?; echo "$rc"; }
[ "$(rgcode tf_routeros_guard needs-guard "$tmp/rg1.json" "$tmp/rgg.json")" = 0 ] && check "router guard: router change is guarded" ok || check "router guard: router change is guarded" no
[ "$(rgcode tf_routeros_guard needs-guard "$tmp/rg2.json" "$tmp/rgg.json")" = 10 ] && check "router guard: netbox-only is 10" ok || check "router guard: netbox-only is 10" no
[ "$(rgcode tf_routeros_guard needs-guard "$tmp/rg3.json" "$tmp/rgg.json")" = 0 ] && check "router guard: empty plan JSON is guarded" ok || check "router guard: empty plan JSON is guarded" no
[ "$(rgcode tf_routeros_guard needs-guard "$tmp/rg4.json" "$tmp/rgg.json")" = 2 ] && check "router guard: unlisted alias is refused" ok || check "router guard: unlisted alias is refused" no
[ "$(rgcode tf_routeros_guard needs-guard "$tmp/rg5.json" "$tmp/rgg.json")" = 0 ] && check "router guard: non-UTF-8 plan is guarded" ok || check "router guard: non-UTF-8 plan is guarded" no
[ "$(rgcode tf_routeros_guard needs-guard "$tmp/rg2.json" "$tmp/missing.json")" = 0 ] && check "router guard: unreadable guard file is guarded" ok || check "router guard: unreadable guard file is guarded" no
if [ "$( (command() { return 1; }; rgcode tf_routeros_guard needs-guard "$tmp/rg2.json" "$tmp/rgg.json") )" = 0 ]; then check "router guard: no python is guarded" ok; else check "router guard: no python is guarded" no; fi

# terraform-apply.yaml: revert_warning is defined before its first use.
wf="$(dirname "$0")/../workflows/terraform-apply.yaml"
def=$(grep -n '^ *revert_warning()' "$wf" | head -1 | cut -d: -f1)
use=$(grep -n 'revert_warning' "$wf" | grep -v 'revert_warning()' | grep -v '^[0-9]*: *#' | head -1 | cut -d: -f1)
if [ -n "$def" ] && [ -n "$use" ] && [ "$def" -lt "$use" ]; then check "workflow: revert_warning defined before use" ok; else check "workflow: revert_warning defined before use (def=$def use=$use)" no; fi

# tf_routeros_deadline_ok: at least 7 minutes left.
echo $(( $(date +%s) + 600 )) >"$tmp/dl1"; echo $(( $(date +%s) + 300 )) >"$tmp/dl2"; echo junk >"$tmp/dl3"
if tf_routeros_deadline_ok "$tmp/dl1" && ! tf_routeros_deadline_ok "$tmp/dl2" && ! tf_routeros_deadline_ok "$tmp/dl3" && ! tf_routeros_deadline_ok "$tmp/none"; then check "router guard: deadline check" ok; else check "router guard: deadline check" no; fi

# tf_mask_value: JSON leaves (fake values) are masked in every form; short
# non-secret leaves, numbers, booleans and braces are not.
(
  has() { grep -qxF -- "::add-mask::$1" <<<"$out"; }
  out=$(tf_mask_value '{"username":"tf","password":"ab","port":8729,"tls":true,"n":{"token":"fake<x>&y\"q"},"l":["fakelistleaf"]}')
  has 'ab' || exit 1
  has 'fakelistleaf' || exit 2
  has 'fake<x>&y"q' && has 'fake<x>&y\"q' && has 'fake\u003cx\u003e\u0026y\"q' || exit 3
  ! has 'tf' && ! has 'true' && ! has '8729' || exit 4
  out=$(tf_mask_value '{"tokens":["fk1"],"password":{"value":"fk2"},"monkey":"a","api_key":"fk3"}')
  has 'fk1' && has 'fk2' && has 'fk3' && ! has 'a' || exit 10
  out=$(tf_mask_value '{"apiKey":"fk4","clientSecret":"fk5","passphrase":"fk6","keyring":"nope"}')
  has 'fk4' && has 'fk5' && has 'fk6' && ! has 'nope' || exit 12
  out=$(tf_mask_value '[1234]')
  has '[1234]' || exit 11
  out=$(tf_mask_value $'{\n  "k": "fakelongvalue"\n}')
  ! has '{' && ! has '}' && has 'fakelongvalue' || exit 5
  out=$(tf_mask_value '"fakequoted"')
  has '"fakequoted"' && has 'fakequoted' || exit 6
  out=$(tf_mask_value '{"secret":"fake%0Avalue\rtail"}')
  has $'fake%250Avalue%0Dtail' || exit 7
  for v in '{"password":""}' '"  "' '' '[]' '{"a":1}'; do
    out=$(tf_mask_value "$v")
    [ -z "$out" ] || ! grep -qv '^::add-mask::.' <<<"$out" || exit 8
  done
  out=$(tf_mask_value $'plain\n   \nsecond')
  [ "$out" = $'::add-mask::plain\n::add-mask::second' ] || exit 9
)
rc=$?
if [ $rc -eq 0 ]; then check "mask value: JSON leaves, escapes, skips" ok; else check "mask value (rc=$rc)" no; fi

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

# tf_stack_gated: the ci-apply-gated tag at HEAD (stubbed terramate) or at
# BEFORE (the stack file in the clone) means gated (0); neither means not (1);
# an unknown BEFORE means gated; a failing list means undecided (2).
TM_FAIL=0
TM_TAGGED=stacks/proxmox
terramate() {
  [ "$TM_FAIL" = 1 ] && return 1
  case "$*" in
    *"--tags ci-apply-gated"*) printf '%s\n' "$TM_TAGGED" ;;
    *) return 1 ;;
  esac
}
gr=$tmp/gr
mkdir -p "$gr/terraform/stacks/proxmox" "$gr/terraform/stacks/dns"
printf 'stack { tags = ["ci-apply", "ci-apply-gated"] }\n' >"$gr/terraform/stacks/proxmox/stack.tm.hcl"
printf 'stack { tags = ["ci-apply"] }\n' >"$gr/terraform/stacks/dns/stack.tm.hcl"
rg() { git -C "$gr" -c user.email=t@t -c user.name=t -c commit.gpgsign=false "$@" >/dev/null 2>&1; }
rg init -q -b main && rg add -A && rg commit -qm tagged
tagged_sha=$(git -C "$gr" rev-parse HEAD)
printf 'stack { tags = ["ci-apply"] }\n' >"$gr/terraform/stacks/proxmox/stack.tm.hcl"
rg add -A && rg commit -qm untagged
untagged_sha=$(git -C "$gr" rev-parse HEAD)
mkdir -p "$gr/terraform/stacks/hosts" "$gr/terraform/stacks/new" "$gr/terraform/stacks/broken"
printf '[{"env":"A","project":"tf-at-home","key":"K"}]' >"$gr/terraform/stacks/proxmox/_provider_env.json"
printf '[{"env":"A","project":"tf-at-home","key":"K"}]' >"$gr/terraform/stacks/dns/_provider_env.json"
printf '[{"env":"A","project":"tf-at-home","key":"K"},{"env":"B","project":"hosts-at-home","key":"L"}]' >"$gr/terraform/stacks/hosts/_provider_env.json"
printf '[]' >"$gr/terraform/stacks/new/_provider_env.json"
printf 'not json' >"$gr/terraform/stacks/broken/_provider_env.json"
gate_case() { # NAME EXPECTED-RC STACK BEFORE
  local rc=0
  (cd "$gr/terraform" && tf_stack_gated "$3" "$4") || rc=$?
  if [ "$rc" -eq "$2" ]; then check "stack gate: $1" ok; else check "stack gate: $1 (rc $rc)" no; fi
}
gate_case "tagged at HEAD" 0 stacks/proxmox "$untagged_sha"
TM_TAGGED=
gate_case "tag removed in this push" 0 stacks/proxmox "$tagged_sha"
gate_case "untagged at both" 1 stacks/proxmox "$untagged_sha"
gate_case "plain stack" 1 stacks/dns "$tagged_sha"
gate_case "stack new in this push" 1 stacks/new "$tagged_sha"
gate_case "uses the hosts-at-home credential, untagged" 0 stacks/hosts "$untagged_sha"
gate_case "unreadable _provider_env.json is gated" 0 stacks/broken "$untagged_sha"
gate_case "missing _provider_env.json is gated" 0 stacks/absent "$untagged_sha"
gate_case "empty before is unknown" 0 stacks/dns ""
gate_case "all-zero before is unknown" 0 stacks/dns 0000000000000000000000000000000000000000
gate_case "before not in the clone is unknown" 0 stacks/dns 1111111111111111111111111111111111111111
TM_FAIL=1
gate_case "failing list is undecided (callers gate)" 2 stacks/dns "$tagged_sha"
TM_FAIL=0

# tf_plan_touches_runner: any change to the runner's VM, or an unreadable
# plan, is refused; the other VM and no-ops are fine.
runner_case() { # NAME EXPECT(touches|clear) JSON
  printf '%s' "$3" >"$tmp/run.json"
  local got=clear
  tf_plan_touches_runner "$tmp/run.json" && got=touches
  if [ "$got" = "$2" ]; then check "runner guard: $1" ok; else check "runner guard: $1 (got $got)" no; fi
}
rv() { # ADDRESS ACTIONS [EXTRA]
  printf '{"format_version":"1.2","resource_changes":[{"address":"%s"%s,"change":{"actions":%s}}]}' "$1" "${3:-}" "$2"
}
runner='proxmox_virtual_environment_vm.vm[\"runner\"]'
runner_case "update" touches "$(rv "$runner" '["update"]')"
runner_case "replace" touches "$(rv "$runner" '["delete","create"]')"
runner_case "delete" touches "$(rv "$runner" '["delete"]')"
runner_case "no-op" clear "$(rv "$runner" '["no-op"]')"
runner_case "read" clear "$(rv "$runner" '["read"]')"
runner_case "another VM" clear "$(rv 'proxmox_virtual_environment_vm.vm[\"dns-a1\"]' '["update"]')"
runner_case "moved from the runner's address" touches "$(rv 'proxmox_virtual_environment_vm.other' '["no-op"]' ",\"previous_address\":\"$runner\"")"
vmn() { # ADDRESS NAME ACTIONS
  printf '{"format_version":"1.2","resource_changes":[{"address":"%s","type":"proxmox_virtual_environment_vm","change":{"actions":%s,"before":{"name":"%s"},"after":{"name":"%s"}}}]}' "$1" "$3" "$2" "$2"
}
runner_case "runner VM under another address" touches "$(vmn 'proxmox_virtual_environment_vm.vm[\"x\"]' runner '["update"]')"
runner_case "other VM name under another address" clear "$(vmn 'proxmox_virtual_environment_vm.vm[\"x\"]' dns-a1 '["update"]')"
runner_case "no changes at all" clear '{"format_version":"1.2"}'
runner_case "unparsable" touches 'not json'
runner_case "empty file" touches ''
runner_case "resource_changes wrong type" touches '{"format_version":"1.2","resource_changes":"x"}'
runner_case "runner change without actions" touches "{\"format_version\":\"1.2\",\"resource_changes\":[{\"address\":\"$runner\",\"change\":{}}]}"
rm -f "$tmp/run.json"

# VM names are public (vms.tf): their keys show in the summary headers. Other
# keys stay redacted, including a cloudflare_dns_record.vm key (proxmox has no
# such resource any more, so it gets no exception).
printf '  # proxmox_virtual_environment_vm.vm["runner"] will be updated in-place\n  # cloudflare_dns_record.vm["dns-a1"] will be created\n  # cloudflare_dns_record.other["secret"] will be created\nPlan: 1 to add, 1 to change, 0 to destroy.\n' >"$tmp/vm.log"
vmh=$(tf_summary_headers "$tmp/vm.log")
if grep -qF 'proxmox_virtual_environment_vm.vm["runner"] will be updated' <<<"$vmh" && ! grep -qF 'dns-a1' <<<"$vmh" && ! grep -qF secret <<<"$vmh"; then check "summary: VM names show, other keys stay redacted" ok; else check "summary: VM names show, other keys stay redacted" no; fi

unset -f terramate rg

# tf_pending_applies: which stacks the drift job treats as pending. The API is
# stubbed with files, and terramate lists what changed since the base it gets.
pend=$tmp/pend
mkdir -p "$pend"
git init -q "$pend/repo"
pgit() { git -C "$pend/repo" -c user.name=t -c user.email=t@example.com -c commit.gpgsign=false "$@"; }
for i in 1 2 3; do pgit commit -q --allow-empty -m "$i"; declare "sha$i=$(pgit rev-parse HEAD)"; done
tf_gh_api() {
  case $1 in
    actions/workflows/*) cat "$pend/runs.json" 2>/dev/null ;;
    actions/runs/*) local r=${1#actions/runs/}; cat "$pend/jobs-${r%%/*}.json" 2>/dev/null ;;
  esac
}
terramate() {
  local a prev="" base="" is_changed=no
  for a in "$@"; do
    if [ "$a" = --changed ]; then is_changed=yes; fi
    if [ "$prev" = --git-change-base ]; then base=$a; fi
    prev=$a
  done
  if [ "$is_changed" = no ]; then return 0; fi
  echo "$base" >"$pend/base"
  printf 'stacks/observability\n'
}
prun() { # ID STATUS CONCLUSION SHA
  local c=null
  if [ -n "$3" ]; then c="\"$3\""; fi
  printf '{"id":%s,"run_number":%s,"status":"%s","conclusion":%s,"head_sha":"%s"}' "$1" "$1" "$2" "$c" "$4"
}
pruns() { local IFS=,; printf '{"workflow_runs":[%s]}' "$*" >"$pend/runs.json"; }
pjobs() { # ID NAME=STATUS...
  local id=$1 j out="" at=${PJOBS_AT:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}
  shift
  for j in "$@"; do out+="${out:+,}{\"name\":\"${j%=*}\",\"status\":\"${j##*=}\",\"created_at\":\"$at\"}"; done
  printf '{"jobs":[%s]}' "$out" >"$pend/jobs-$id.json"
}
pcase() { # NAME WANT (space separated, or "error")
  local got
  rm -f "$pend/base"
  got=$(cd "$pend/repo" && p=() && if tf_pending_applies p; then echo "${p[*]}"; else echo error; fi)
  if [ "$got" = "$2" ]; then check "pending: $1" ok; else check "pending: $1 (got '$got')" no; fi
}
pruns "$(prun 1 completed success "$sha1")" "$(prun 2 completed failure "$sha2")"
pcase "nothing active, a failed apply is not pending" ""
pruns "$(prun 2 waiting "" "$sha2")" "$(prun 1 completed success "$sha1")"
pjobs 2 "Announce on the PR=completed" "Apply stacks/dns=completed" "Apply stacks/clusters/mini=waiting"
pcase "only the unfinished apply job's stack" "stacks/clusters/mini"
ago() { jq -nr --argjson h "$1" 'now - $h * 3600 | floor | todate'; }
PJOBS_AT=$(ago 47) pjobs 2 "Announce on the PR=completed" "Apply stacks/clusters/mini=waiting"
pcase "a 47-hour wait is still pending" "stacks/clusters/mini"
PJOBS_AT=$(ago 49) pjobs 2 "Announce on the PR=completed" "Apply stacks/clusters/mini=waiting"
pcase "a 49-hour wait is drift again" ""
PJOBS_AT=bad pjobs 2 "Announce on the PR=completed" "Apply stacks/clusters/mini=waiting"
pcase "unreadable created_at" error
pruns "$(prun 3 pending "" "$sha3")" "$(prun 2 waiting "" "$sha2")" "$(prun 1 completed success "$sha1")"
pjobs 3
PJOBS_AT=$(ago 49) pjobs 2 "Announce on the PR=completed" "Apply stacks/observability=waiting"
pcase "an old wait is drift even if a queued run changes the stack" ""
pjobs 2 "Announce on the PR=completed" "Apply stacks/dns=completed" "Apply stacks/clusters/mini=waiting"
pruns "$(prun 3 pending "" "$sha3")" "$(prun 2 waiting "" "$sha2")" "$(prun 1 completed success "$sha1")"
pjobs 3
pcase "a queued run adds what changed since the waiting one" "stacks/clusters/mini stacks/observability"
if [ "$(cat "$pend/base" 2>/dev/null)" = "$sha2" ]; then check "pending: diffs from the run before" ok; else check "pending: diffs from the run before" no; fi
pruns "$(prun 3 in_progress "" "$sha3")" "$(prun 2 completed cancelled "$sha2")" "$(prun 1 completed success "$sha1")"
pjobs 3 "Plan changed ci-apply stacks=in_progress"
pcase "a run still planning" "stacks/observability"
if [ "$(cat "$pend/base" 2>/dev/null)" = "$sha1" ]; then check "pending: a cancelled run is not the base" ok; else check "pending: a cancelled run is not the base" no; fi
pruns "$(prun 3 pending "" "$sha3")"
pcase "no run before it" error
rm -f "$pend/jobs-3.json"
pcase "jobs unreadable" error
echo 'not json' >"$pend/runs.json"
pcase "runs unreadable" error
rm -f "$pend/runs.json"
pcase "API down" error
unset -f terramate tf_gh_api

# tf_stack_changed: did the pushed range BEFORE..HEAD change the stack? 0 yes,
# 1 no, 2 undecided (callers gate). terramate is stubbed to list TM_CHANGED for
# --changed (and record the base it got), and the plannable stacks otherwise;
# git is wrapped so a diff can fail. A throwaway repo supplies the commits.
TM_CHANGED=""
TM_FAIL=0
GIT_DIFF_FAIL=0
terramate() {
  local a prev="" is_changed=no
  [ "$TM_FAIL" = 1 ] && return 1
  for a in "$@"; do
    if [ "$a" = --changed ]; then is_changed=yes; fi
    if [ "$prev" = --git-change-base ]; then echo "$a" >"$tmp/ch-base"; fi
    prev=$a
  done
  if [ "$is_changed" = yes ]; then
    if [ -n "$TM_CHANGED" ]; then printf '%s\n' "$TM_CHANGED"; fi
  else
    printf 'stacks/dns\nstacks/clusters/mini-services\n'
  fi
}
git() {
  if [ "$GIT_DIFF_FAIL" = 1 ] && [[ " $* " == *" diff "* ]]; then return 128; fi
  command git "$@"
}
ch=$tmp/ch
mkdir -p "$ch/terraform/stacks/dns" "$ch/cluster-apps/mini/default/app"
cg() { command git -C "$ch" -c user.email=t@t -c user.name=t -c commit.gpgsign=false "$@" >/dev/null 2>&1; }
echo a >"$ch/terraform/stacks/dns/main.tf"
cg init -q -b main && cg add -A && cg commit -qm base
c0=$(command git -C "$ch" rev-parse HEAD)
echo b >>"$ch/terraform/stacks/dns/main.tf"
cg commit -qam dns
c1=$(command git -C "$ch" rev-parse HEAD)
echo "oidc: {}" >"$ch/cluster-apps/mini/default/app/infra.yaml"
cg add -A && cg commit -qm infra
c2=$(command git -C "$ch" rev-parse HEAD)
cg checkout -q -b side "$c0" && cg commit -q --allow-empty -m side
side=$(command git -C "$ch" rev-parse HEAD)
cg checkout -q main
changed_case() { # NAME EXPECTED-RC STACK BEFORE
  local rc=0
  (cd "$ch/terraform" && tf_stack_changed "$3" "$4" >/dev/null 2>&1) || rc=$?
  if [ "$rc" -eq "$2" ]; then check "stack changed: $1" ok; else check "stack changed: $1 (rc $rc)" no; fi
}
cg checkout -q "$c1"
TM_CHANGED=stacks/dns
rm -f "$tmp/ch-base"
changed_case "changed in the range" 0 stacks/dns "$c0"
if [ "$(cat "$tmp/ch-base" 2>/dev/null)" = "$c0" ]; then check "stack changed: terramate gets BEFORE as the base" ok; else check "stack changed: terramate gets BEFORE as the base" no; fi
changed_case "another stack, not this one" 1 stacks/observability "$c0"
TM_CHANGED=""
changed_case "not changed in the range" 1 stacks/dns "$c0"
changed_case "empty range (before is HEAD)" 1 stacks/dns "$c1"
cg checkout -q main
changed_case "infra.yaml only: mini-services changed" 0 stacks/clusters/mini-services "$c1"
changed_case "infra.yaml only: dns not changed" 1 stacks/dns "$c1"
changed_case "infra.yaml in a longer range" 0 stacks/clusters/mini-services "$c0"
changed_case "empty before" 2 stacks/dns ""
changed_case "all-zero before" 2 stacks/dns 0000000000000000000000000000000000000000
changed_case "before not in the clone" 2 stacks/dns 1111111111111111111111111111111111111111
changed_case "before not an ancestor of HEAD (force-push)" 2 stacks/dns "$side"
cg checkout -q "$c1"
changed_case "before ahead of HEAD is not an ancestor" 2 stacks/dns "$c2"
cg checkout -q main
TM_FAIL=1
changed_case "terramate failing" 2 stacks/dns "$c0"
TM_FAIL=0
GIT_DIFF_FAIL=1
changed_case "git diff failing" 2 stacks/clusters/mini-services "$c1"
TM_CHANGED=stacks/dns
changed_case "git diff failing, even for a stack terramate lists" 2 stacks/dns "$c1"
GIT_DIFF_FAIL=0
TM_CHANGED=""
# Documentation doesn't count: terramate must be asked against a base whose
# *.md files are already HEAD's, so the range it sees holds only the rest.
# md_case NAME WANT-DIFF (the files left between that base and HEAD, comma
# separated) BEFORE
md_case() {
  local base left
  rm -f "$tmp/ch-base"
  (cd "$ch/terraform" && tf_stack_changed stacks/dns "$3" >/dev/null 2>&1) || true
  base=$(cat "$tmp/ch-base" 2>/dev/null) || base=""
  left=$(command git -C "$ch" diff --name-only "$base" HEAD 2>/dev/null | paste -sd, -) || left=error
  if [ -n "$base" ] && [ "$left" = "$2" ]; then check "stack changed: $1" ok; else check "stack changed: $1 (left '$left')" no; fi
}
cg checkout -q main
m0=$(command git -C "$ch" rev-parse HEAD)
echo "# dns" >"$ch/terraform/stacks/dns/README.md"
cg add -A && cg commit -qm readme
md_case "README-only: terramate sees no change" "" "$m0"
m1=$(command git -C "$ch" rev-parse HEAD)
echo "more" >>"$ch/terraform/stacks/dns/README.md"
echo "c" >>"$ch/terraform/stacks/dns/main.tf"
cg commit -qam "md and tf"
md_case ".md plus .tf: terramate sees the .tf only" "terraform/stacks/dns/main.tf" "$m1"
m2=$(command git -C "$ch" rev-parse HEAD)
mkdir -p "$ch/docs"
echo "# doc" >"$ch/docs/X.md"
echo "# top" >"$ch/README.md"
cg add -A && cg commit -qm docs
md_case ".md outside the stack, top level too: no change" "" "$m2"
m3=$(command git -C "$ch" rev-parse HEAD)
cg rm -q terraform/stacks/dns/README.md docs/X.md && cg commit -qm "rm md"
md_case "deleted .md files: no change" "" "$m3"
md_case "a longer range: only the .tf is left" "terraform/stacks/dns/main.tf" "$m0"
r1=$(tf_stack_changed_reason 1)
r2=$(tf_stack_changed_reason 2)
if [ "$r1" = "changes not from this merge (NetBox, drift, or an earlier merge that wasn't applied)" ] \
  && grep -qF "$r1" <<<"$r2" && [ "$r1" != "$r2" ]; then
  check "stack changed: reasons" ok
else
  check "stack changed: reasons" no
fi
unset -f terramate git

# The real terramate (when it's on PATH; CI's terraform-check job sets
# TF_CI_REQUIRE_TERRAMATE=1 so a missing one fails there), in a throwaway repo
# laid out like this one: terraform/stacks/a uses a local module, b watches an
# inventory file, c is plain.
if command -v terramate >/dev/null 2>&1; then
  rt=$tmp/realtm
  mkdir -p "$rt/terraform/stacks/a" "$rt/terraform/stacks/b" "$rt/terraform/stacks/c" "$rt/terraform/modules/m" "$rt/inventory"
  printf 'terramate {\n  config {\n  }\n}\n' >"$rt/terraform/terramate.tm.hcl"
  printf 'stack {\n  id = "a"\n}\n' >"$rt/terraform/stacks/a/stack.tm.hcl"
  printf 'stack {\n  id    = "b"\n  watch = ["/inventory/hosts.yaml"]\n}\n' >"$rt/terraform/stacks/b/stack.tm.hcl"
  printf 'stack {\n  id = "c"\n}\n' >"$rt/terraform/stacks/c/stack.tm.hcl"
  printf 'module "m" {\n  source = "../../modules/m"\n}\n' >"$rt/terraform/stacks/a/main.tf"
  for s in b c; do echo "# $s" >"$rt/terraform/stacks/$s/main.tf"; done
  echo "# m" >"$rt/terraform/modules/m/main.tf"
  echo "hosts: {}" >"$rt/inventory/hosts.yaml"
  echo "# c" >"$rt/terraform/stacks/c/README.md"
  printf '**/.terraform/*\n' >"$rt/.gitignore"
  rtg() { command git -C "$rt" -c user.email=t@t -c user.name=t -c commit.gpgsign=false "$@" >/dev/null 2>&1; }
  rtg init -q -b main && rtg add -A && rtg commit -qm base
  rt_case() { # NAME WANT(comma separated, or "error") BEFORE
    local got
    got=$(cd "$rt/terraform" && l=() && if tf_changed_stacks l "$3" >/dev/null 2>&1; then printf '%s\n' "${l[@]}" | sed '/^$/d' | sort | paste -sd, -; else echo error; fi)
    if [ "$got" = "$2" ]; then check "real terramate: $1" ok; else check "real terramate: $1 (got '$got')" no; fi
  }
  r0=$(command git -C "$rt" rev-parse HEAD)
  echo "# m2" >>"$rt/terraform/modules/m/main.tf"
  rtg commit -qam module
  rt_case "module-only change" stacks/a "$r0"
  r1=$(command git -C "$rt" rev-parse HEAD)
  echo "hosts: {x: 1}" >"$rt/inventory/hosts.yaml"
  rtg commit -qam watched
  rt_case "watched-file change" stacks/b "$r1"
  r2=$(command git -C "$rt" rev-parse HEAD)
  echo "more" >>"$rt/terraform/stacks/c/README.md"
  rtg commit -qam readme
  rt_case "README-only change" "" "$r2"
  r3=$(command git -C "$rt" rev-parse HEAD)
  echo "more" >>"$rt/terraform/stacks/c/README.md"
  echo "# c2" >>"$rt/terraform/stacks/c/main.tf"
  rtg commit -qam "md and tf"
  rt_case ".md plus .tf" stacks/c "$r3"
  rt_case "the whole range" "stacks/a,stacks/b,stacks/c" "$r0"
  r4=$(command git -C "$rt" rev-parse HEAD)
  rtg checkout -q --detach "$r4"
  rt_case "detached HEAD" "stacks/a,stacks/b,stacks/c" "$r0"
  rtg checkout -q --detach "$r3"
  rt_case "detached HEAD, README-only range" "" "$r2"
  rtg checkout -q --detach "$r4"
  mkdir -p "$rt/terraform/stacks/a/.terraform"
  touch "$rt/terraform/stacks/a/.terraform/x"
  rt_case "ignored files don't count" "" "$r4"
  touch "$rt/terraform/stacks/c/untracked"
  rt_case "an untracked file counts (call before tofu init)" stacks/c "$r4"
  rm -f "$rt/terraform/stacks/c/untracked"
  rt_case "a force-push base is undecided" error "$(command git -C "$rt" -c user.email=t@t -c user.name=t commit-tree -m x "$r0^{tree}" 2>/dev/null)"
  if [ -z "$(command git -C "$rt" status --porcelain 2>/dev/null)" ]; then check "real terramate: leaves the clone clean" ok; else check "real terramate: leaves the clone clean" no; fi
  unset -f rtg rt_case
elif [ "${TF_CI_REQUIRE_TERRAMATE:-0}" = 1 ]; then
  check "real terramate: terramate is not on PATH" no
else
  echo "skip real terramate: not on PATH (CI's terraform-check job runs these)"
fi

# End to end: tf-apply-plan.sh and the apply job's "Re-plan, compare and
# apply" step (extracted from terraform-apply.yaml), against a throwaway repo
# with two ci-apply stacks, a and b: e0..e1 changes only a, e1..HEAD only b's
# README. terramate and tofu are stub executables on PATH: terramate lists
# what `git diff` shows changed under each stack, tofu plans whatever E2E_*
# says for the stack it runs in. Nothing here reads Doppler (_provider_env.json
# is empty).
e2e=$tmp/e2e
bin=$tmp/e2e-bin
mkdir -p "$e2e/.github/scripts" "$e2e/terraform/stacks/a" "$e2e/terraform/stacks/b" "$bin"
cp "$here/tf-ci.sh" "$here/tf-apply-plan.sh" "$e2e/.github/scripts/"
for s in a b; do
  printf 'stack { tags = ["ci-apply"] }\n' >"$e2e/terraform/stacks/$s/stack.tm.hcl"
  printf '[]' >"$e2e/terraform/stacks/$s/_provider_env.json"
  echo "# $s" >"$e2e/terraform/stacks/$s/main.tf"
done
cat >"$bin/terramate" <<'STUB'
#!/usr/bin/env bash
base="" prev="" is_changed=no
for a in "$@"; do
  if [ "$a" = --changed ]; then is_changed=yes; fi
  if [ "$prev" = --git-change-base ]; then base=$a; fi
  prev=$a
done
if [ "$is_changed" = yes ] && [ "${E2E_TM_FAIL_CHANGED:-0}" = 1 ]; then exit 1; fi
case "$*" in *"--tags gated"* | *"--tags ci-apply-gated"*) exit 0 ;; esac
for s in stacks/a stacks/b; do
  if [ "$is_changed" = no ]; then echo "$s"
  elif ! git diff --quiet "$base" HEAD -- "$s"; then echo "$s"; fi
done
STUB
cat >"$bin/tofu" <<'STUB'
#!/usr/bin/env bash
s=$(basename "$PWD")
rcv=E2E_RC_$s logv=E2E_LOG_$s jsonv=E2E_JSON_$s
case $1 in
  init) exit 0 ;;
  plan)
    for a in "$@"; do case $a in -out=*) : >"${a#-out=}" ;; esac; done
    printf '%s\n' "${!logv:-}"
    exit "${!rcv:-0}" ;;
  show) printf '%s' "${!jsonv:-}" ;;
  apply) echo "$s" >>"$E2E_APPLIED"; echo "Apply complete! Resources: 0 added, 1 changed, 0 destroyed." ;;
  *) exit 1 ;;
esac
STUB
chmod +x "$bin/terramate" "$bin/tofu"
eg() { command git -C "$e2e" -c user.email=t@t -c user.name=t -c commit.gpgsign=false "$@" >/dev/null 2>&1; }
eg init -q -b main && eg add -A && eg commit -qm base
e0=$(command git -C "$e2e" rev-parse HEAD)
echo "# changed" >>"$e2e/terraform/stacks/a/main.tf"
eg commit -qam a
e1=$(command git -C "$e2e" rev-parse HEAD)
echo "# docs" >"$e2e/terraform/stacks/b/README.md"
eg add -A && eg commit -qm readme
eg checkout -q -b side "$e0" && eg commit -q --allow-empty -m side
eside=$(command git -C "$e2e" rev-parse HEAD)
eg checkout -q main

upd_log=$'  # x.y will be updated in-place\nPlan: 0 to add, 1 to change, 0 to destroy.'
upd_json='{"format_version":"1.2","resource_changes":[{"address":"x.y","type":"x","change":{"actions":["update"]}}]}'
out_log=$'Changes to Outputs:\n  ~ id = "a" -> "b"'
out_json='{"format_version":"1.2","output_changes":{"id":{"actions":["update"]}}}'
e2e_set() { # STACK RC LOG JSON
  export "E2E_RC_$1=$2" "E2E_LOG_$1=$3" "E2E_JSON_$1=$4"
}
# plan_run BEFORE: runs tf-apply-plan.sh; leaves the matrix in $tmp/e2e-matrix
# and the summary in $tmp/e2e-summary.
plan_run() {
  local rt=$tmp/e2e-rt
  rm -rf "$rt"; mkdir -p "$rt"
  : >"$rt/out"; : >"$rt/summary"
  (cd "$e2e" && PATH="$bin:$PATH" MODE=readonly BEFORE="$1" RUNNER_TEMP="$rt" GITHUB_OUTPUT="$rt/out" \
    GITHUB_STEP_SUMMARY="$rt/summary" GITHUB_SHA="$e1" bash .github/scripts/tf-apply-plan.sh >/dev/null 2>&1) || true
  sed -n 's/^matrix=//p' "$rt/out" | tail -1 >"$tmp/e2e-matrix"
  cp "$rt/summary" "$tmp/e2e-summary"
}
# gated_of STACK: "true", "false", or "absent" (not in the matrix).
gated_of() { jq -r --arg s "stacks/$1" '[.[] | select(.stack == $s)] | if length == 0 then "absent" else .[0].gated | tostring end' "$tmp/e2e-matrix" 2>/dev/null || echo error; }
plan_case() { # NAME STACK WANT
  local got
  got=$(gated_of "$2")
  if [ "$got" = "$3" ]; then check "plan script: $1" ok; else check "plan script: $1 (got $got)" no; fi
}
drift_text="changes not from this merge (NetBox, drift, or an earlier merge that wasn't applied)"

e2e_set a 2 "$upd_log" "$upd_json"
e2e_set b 2 "$upd_log" "$upd_json"
plan_run "$e0"
plan_case "changed stack with an update applies ungated" a false
plan_case "unchanged stack with an update is gated" b true
if grep -qF "$drift_text" "$tmp/e2e-summary"; then check "plan script: summary gives the reason" ok; else check "plan script: summary gives the reason" no; fi
e2e_set b 0 "No changes. Your infrastructure matches the configuration." ""
plan_run "$e0"
plan_case "unchanged stack with no changes is not applied" b absent
plan_case "changed stack still applies ungated" a false
e2e_set a 2 "$out_log" "$out_json"
e2e_set b 2 "$out_log" "$out_json"
plan_run "$e0"
plan_case "outputs-only plan of a changed stack applies ungated" a false
plan_case "outputs-only plan of an unchanged stack is gated" b true
e2e_set a 2 "$upd_log" "$upd_json"
e2e_set b 2 "$upd_log" "$upd_json"
plan_run ""
plan_case "empty before (workflow_dispatch) gates a changed stack" a true
plan_case "empty before (workflow_dispatch) gates an unchanged stack" b true
plan_run 0000000000000000000000000000000000000000
plan_case "all-zero before gates" a true
plan_run "$e1"
plan_case "README-only merge: drift in that stack stays gated" b true
plan_case "README-only merge: drift elsewhere stays gated" a true
plan_run "$eside"
plan_case "before not an ancestor (force-push) gates a changed stack" a true
export E2E_TM_FAIL_CHANGED=1
plan_run "$e0"
unset E2E_TM_FAIL_CHANGED
plan_case "terramate failing gates a changed stack" a true

# The apply job's step, run as GitHub runs it (bash -e).
apply_sh=$tmp/e2e-apply.sh
awk '
  /^      - name: Re-plan, compare and apply$/ { found = 1; next }
  found && /^        run: \|$/ { inrun = 1; next }
  inrun && /^      - name:/ { exit }
  inrun { sub(/^          /, ""); print }
' "$here/../workflows/terraform-apply.yaml" >"$apply_sh"
if grep -q 'tf_stack_changed "\$STACK" "\$BEFORE"' "$apply_sh" && grep -q 'tofu apply -input=false' "$apply_sh"; then
  check "apply step: extracted from the workflow" ok
else
  check "apply step: extracted from the workflow" no
fi
# apply_case NAME STACK GATED BEFORE WANT(applied|refused|no-op)
apply_case() {
  local rt=$tmp/e2e-art rc=0 got hash
  rm -rf "$rt"; mkdir -p "$rt"
  : >"$rt/summary"; : >"$rt/applied"
  local logv=E2E_LOG_$2
  printf '%s\n' "${!logv}" >"$rt/expected.log"
  hash=$(tf_summary_hash "$rt/expected.log")
  (cd "$e2e" && PATH="$bin:$PATH" STACK="stacks/$2" EXPECTED_HASH="$hash" GATED="$3" BEFORE="$4" ENVNAME=x \
    RUNNER_TEMP="$rt" GITHUB_STEP_SUMMARY="$rt/summary" E2E_APPLIED="$rt/applied" bash -e "$apply_sh" >/dev/null 2>&1) || rc=$?
  if [ -s "$rt/applied" ]; then got=applied
  elif [ "$rc" -ne 0 ] && grep -q '\*\*refused\*\*' "$rt/outcome.md" 2>/dev/null; then got=refused
  elif [ "$rc" -eq 0 ]; then got=no-op
  else got="failed rc=$rc"; fi
  if [ "$got" = "$5" ]; then check "apply step: $1" ok; else check "apply step: $1 (got $got)" no; fi
  if [ "$5" = refused ] && [ "$got" = refused ] && [ "$2" = b ] && ! grep -qF "$drift_text" "$rt/summary"; then
    check "apply step: $1: summary gives the reason" no
  fi
}
e2e_set a 2 "$upd_log" "$upd_json"
e2e_set b 2 "$upd_log" "$upd_json"
apply_case "changed stack, ungated job, applies" a false "$e0" applied
apply_case "unchanged stack, ungated job, refuses" b false "$e0" refused
apply_case "unchanged stack, gated job, applies" b true "$e0" applied
apply_case "empty before, ungated job, refuses" a false "" refused
apply_case "before not an ancestor, ungated job, refuses" a false "$eside" refused
apply_case "before not an ancestor, gated job, applies" a true "$eside" applied
e2e_set b 2 "$out_log" "$out_json"
apply_case "outputs-only, unchanged stack, ungated job, refuses" b false "$e0" refused
e2e_set b 0 "No changes. Your infrastructure matches the configuration." ""
apply_case "unchanged stack with no changes any more" b false "$e0" no-op
unset E2E_RC_a E2E_LOG_a E2E_JSON_a E2E_RC_b E2E_LOG_b E2E_JSON_b

exit "$fails"
