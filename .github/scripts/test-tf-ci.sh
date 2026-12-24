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

exit "$fails"
