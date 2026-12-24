#!/usr/bin/env bash
# The plan step of terraform-apply.yaml. Run from the repo root, after the
# credentials are in the environment (tf_read_credentials). Two jobs run it:
#
#   MODE=readonly  the `plan` job: read-only credentials, every ci-apply stack
#                  WITHOUT ci-plan-exclude.txt.
#   MODE=full      the `plan-full` job, bound to the tofu-apply Environment so
#                  it can read the ci-apply credentials: every ci-apply stack
#                  WITH ci-plan-exclude.txt, planned in full (no excludes).
#                  Plan only; nothing is applied here.
#
# BEFORE is the push's previous commit (for tf_stack_gated and
# tf_changed_stacks; empty in a workflow_dispatch, so every stack with changes
# waits for approval).
#
# Outputs (GITHUB_OUTPUT): matrix (JSON [{stack, idx, gated, hash}]), the
# public-safe comment `lines` and plan_outcome. Nothing here prints a plan: the
# plan and its JSON go to files that are removed on every exit, and the job
# summary holds only resource headers and counts. See the terraform-apply.yaml
# header for the design.
set -uo pipefail
umask 077
root=$PWD
source "$root/.github/scripts/tf-ci.sh"
mode=${MODE:-}
case $mode in readonly | full) ;; *)
  echo "::error::MODE must be readonly or full"
  exit 1
  ;;
esac
before=${BEFORE:-}
out=$RUNNER_TEMP/plan-$mode
mkdir -p "$out"
summary=$GITHUB_STEP_SUMMARY
lines=$RUNNER_TEMP/apply-lines-$mode.md
: >"$lines"

# On every exit: drop the plan files, then emit the public-safe outputs (the
# comment lines, counts only, and the outcome).
emit_outputs() {
  local st=$?
  rm -rf "$out"
  {
    if [ "$st" -eq 0 ]; then echo "plan_outcome=success"; else echo "plan_outcome=failed"; fi
    echo "lines<<TF_LINES_EOF"
    if [ -f "$lines" ]; then cat "$lines"; fi
    echo "TF_LINES_EOF"
  } >>"$GITHUB_OUTPUT"
  rm -f "$lines"
}
trap emit_outputs EXIT
failed=false
matrix='[]'

# Every ci-apply stack is planned on every push, not just the changed ones: a
# skipped or cancelled run, a failed plan or a rejected approval is retried by
# the next push, though for approval: its changes aren't in that push's range
# (tf_changed_stacks). Only stacks whose plan has changes (exit code 2) reach the
# matrix. --run-order gives the apply order; idx keeps it when the two plan
# jobs' matrices are merged.
cd terraform || exit 1
tf_list all --tags ci-apply --no-tags laptop-only,ci-skip || exit 1
# The `gated` tag no longer exists (gating comes from the plan and the
# ci-apply-gated tag). A stack still carrying it was written for the old rule.
tf_list legacy --tags gated || exit 1
if [ ${#legacy[@]} -gt 0 ]; then
  echo "::error::stack(s) still carry the removed 'gated' tag: ${legacy[*]}. Remove the tag, or use ci-apply-gated."
  exit 1
fi
# The stacks this push changed, once, before any tofu init (Terramate counts
# untracked files as changes). Undecided (rc 2) gates every stack with changes.
changed_stacks=()
changed_list_rc=0
tf_changed_stacks changed_stacks "$before" || changed_list_rc=$?
stacks=()
idxs=()
for i in "${!all[@]}"; do
  if [ -f "${all[$i]}/ci-plan-exclude.txt" ]; then
    if [ "$mode" = full ]; then stacks+=("${all[$i]}"); idxs+=("$i"); fi
  elif [ "$mode" = readonly ]; then
    stacks+=("${all[$i]}"); idxs+=("$i")
  fi
done
echo "Stacks to plan ($mode):"
printf '%s\n' "${stacks[@]:-none}"

if [ ${#stacks[@]} -eq 0 ]; then
  echo "matrix=[]" >>"$GITHUB_OUTPUT"
  exit 0
fi

{
  echo "### Terraform apply: plan ($mode)"
  echo
  echo "Commit \`${GITHUB_SHA::7}\`. Resource headers and counts only. Approve the apply jobs only if this is what you expect."
} >>"$summary"

fail_step() {
  failed=true
  tf_comment_line "$1" "plan failed" "not applied; see the run" >>"$lines"
  printf '\n#### `%s`\n\nFailed at step: **%s**. See the job log (the plan itself is not printed).\n' "$1" "$2" >>"$summary"
}

for n in "${!stacks[@]}"; do
  stack=${stacks[$n]}
  idx=${idxs[$n]}
  echo "::group::$stack"
  # tf_stack_gated: 0 gated, 1 not, 2 undecided (gated).
  gate_rc=0
  tf_stack_gated "$stack" "$before" || gate_rc=$?
  always_gated=true
  if [ "$gate_rc" -eq 1 ]; then always_gated=false; fi
  # 0 this push changed the stack, 1 not, 2 undecided (both gate a plan with
  # changes).
  if [ "$changed_list_rc" -ne 0 ]; then changed_rc=2
  elif tf_in_list "$stack" "${changed_stacks[@]}"; then changed_rc=0
  else changed_rc=1; fi
  cd "$root/terraform/$stack" || exit 1
  if ! tf_export_provider_env; then fail_step "$stack" "provider credentials"; echo "::endgroup::"; cd "$root/terraform" || exit 1; continue; fi
  if ! tofu init -input=false -lockfile=readonly -no-color >"$out/init.log" 2>&1; then fail_step "$stack" "tofu init"; echo "::endgroup::"; cd "$root/terraform" || exit 1; continue; fi
  rm -f "$out/tfplan" "$out/plan.json"
  # A bare plan exiting 2 (changes) must not end the step.
  rc=0
  tofu plan -lock=false -no-color -input=false -detailed-exitcode -out="$out/tfplan" >"$out/plan.log" 2>&1 || rc=$?
  case $rc in 0 | 2) ;; *) fail_step "$stack" "tofu plan"; echo "::endgroup::"; cd "$root/terraform" || exit 1; continue ;; esac
  EXCLUDES=()
  tf_summary_block "$stack" "$out/plan.log" >>"$summary"
  if [ $rc -eq 0 ]; then tf_comment_line "$stack" "no changes" >>"$lines"; fi
  if [ $rc -eq 2 ]; then
    # A plan with changes must show a totals line, or the summary and its
    # hash would be blind to what is being applied.
    if [ -z "$(tf_summary_totals "$out/plan.log")" ]; then fail_step "$stack" "plan has changes but no summary line; refusing"; echo "::endgroup::"; cd "$root/terraform" || exit 1; continue; fi
    # The JSON goes to a file and is never printed; a failure to produce it
    # leaves the file empty, which the gate and the runner guard treat as
    # gated and refused (fail closed).
    tofu show -json -no-color "$out/tfplan" >"$out/plan.json" 2>/dev/null || : >"$out/plan.json"
    if tf_plan_touches_runner "$out/plan.json"; then
      failed=true
      tf_comment_line "$stack" "refused" "the plan changes the runner's own VM (or could not be read); CI never applies that, apply it from the laptop" >>"$lines"
      printf '\n> [!CAUTION]\n> **Refused**: the plan changes the runner'"'"'s own VM, or its JSON could not be read. CI never applies that; apply it from the laptop.\n' >>"$summary"
      echo "::endgroup::"; cd "$root/terraform" || exit 1; continue
    fi
    # Every reason that applies, so the approver sees all of them. Any plan
    # with changes counts here, an outputs-only one included: if this push
    # didn't change the stack, it waits.
    reasons=()
    if [ "$always_gated" = true ]; then reasons+=("this stack always waits for approval (ci-apply-gated or the Proxmox credential)"); fi
    if [ "$changed_rc" -ne 0 ]; then reasons+=("$(tf_stack_changed_reason "$changed_rc")"); fi
    if gate_reason=$(tf_plan_gate "$out/plan.json" "$out/plan.log"); then reasons+=("$gate_reason"); fi
    is_gated=false
    if [ ${#reasons[@]} -gt 0 ]; then
      is_gated=true
      reason=$(printf '%s; ' "${reasons[@]}")
      reason=${reason%; }
    fi
    if [ "$is_gated" = true ]; then
      tf_comment_line "$stack" "waiting for approval" "in tofu-apply-gated: $reason" tofu-apply-gated >>"$lines"
      printf '\n> [!IMPORTANT]\n> **Waiting for approval** in `tofu-apply-gated`: %s.\n' "$reason" >>"$summary"
    else
      tf_comment_line "$stack" "applying now" "in tofu-apply (nothing that needs approval)" tofu-apply >>"$lines"
      printf '\nNothing that needs approval (this push changed the stack, and no destroys, replaces, forgets or creates of a type in TF_GATE_ON_CREATE): applies straight away in `tofu-apply`.\n' >>"$summary"
    fi
    matrix=$(jq -c --arg stack "$stack" --argjson idx "$idx" --argjson gated "$is_gated" --arg hash "$(tf_summary_hash "$out/plan.log")" \
      '. + [{stack: $stack, idx: $idx, gated: $gated, hash: $hash}]' <<<"$matrix")
  fi
  rm -f "$out/plan.log" "$out/init.log" "$out/tfplan" "$out/plan.json"
  echo "::endgroup::"
  cd "$root/terraform" || exit 1
done

echo "matrix=$matrix" >>"$GITHUB_OUTPUT"
if [ "$failed" = true ]; then
  echo "At least one stack failed to plan or was refused; it is not applied (the others are applied, if their plans were fine)."
  exit 1
fi
