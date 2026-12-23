# Rotating the state passphrase

Every stack's state and saved plans are encrypted with a passphrase
(`terraform/terramate.tm.hcl`): `TOFU_STATE_PASSPHRASE` for most stacks, and
`TOFU_STATE_PASSPHRASE_LAPTOP` for `laptop-only` ones (foundation, netbox).
Both live in Doppler `tf-at-home/prd`. `ci` holds its own copy of
`TOFU_STATE_PASSPHRASE`, and `ci-apply` holds a reference to prd's
(`${prd.TOFU_STATE_PASSPHRASE}`). Keep a copy of the laptop passphrase in
Bitwarden: losing it makes foundation's and netbox's state unreadable.

## How it works

OpenTofu stores each key provider's salt in the state under that provider's
alias, and only the primary provider writes one. So the encryption block
carries two generations:

- `main` uses the current passphrase and writes under the current alias.
- `previous` is a read-only fallback that reads the alias before it. Its
  passphrase is `TF_VAR_state_passphrase_previous`, which `task tf:*` reads
  from `TOFU_STATE_PASSPHRASE_PREVIOUS` (`TOFU_STATE_PASSPHRASE_LAPTOP_PREVIOUS`
  for laptop-only stacks), and which CI reads from `TOFU_STATE_PASSPHRASE_PREVIOUS`
  in its own config. When that key is absent, the fallback uses the current
  passphrase.

| Generation | `main` alias | `previous` alias |
| --- | --- | --- |
| 1 (until Dec 2026) | none (`key_provider.pbkdf2.main`) | - |
| 2 | `state-key-2` | `key_provider.pbkdf2.main` |
| 3 (next rotation) | `state-key-3` | `state-key-2` |

Aliases are literal strings, so **each rotation needs a PR that moves to the
next generation**. Merge that PR only at step 3, never earlier. Once it's
merged, any state write uses the new alias. If the old passphrase were still
current at that point, it would encrypt state under the new alias, which the
new passphrase can't read later.

Never print a passphrase. Every step pipes values between configs. Run each
block exactly as written: the blocks run under `bash` with `pipefail`, so a
failed read can never set an empty value. They behave the same from zsh.

`check` below compares two Doppler keys without printing either one. It prints
`same`, `DIFFERENT` or `ERROR` (when a read fails or a value is empty). Steps 1
and 2 use it:

```sh
bash <<'EOF'
set -uo pipefail
g() { doppler secrets get "$2" -p tf-at-home -c "$1" --plain; }
check() {
  local a b
  if a=$(g "$1" "$2") && b=$(g "$3" "$4") && [ -n "$a" ] && [ -n "$b" ]; then
    if [ "$a" = "$b" ]; then echo "same: $1/$2 = $3/$4"; else echo "DIFFERENT: $1/$2 vs $3/$4"; fi
  else
    echo "ERROR: could not read $1/$2 or $3/$4"
  fi
}
check prd TOFU_STATE_PASSPHRASE prd TOFU_STATE_PASSPHRASE_PREVIOUS
check prd TOFU_STATE_PASSPHRASE_LAPTOP prd TOFU_STATE_PASSPHRASE_LAPTOP_PREVIOUS
check ci TOFU_STATE_PASSPHRASE ci TOFU_STATE_PASSPHRASE_PREVIOUS
check prd TOFU_STATE_PASSPHRASE_PREVIOUS ci-apply TOFU_STATE_PASSPHRASE_PREVIOUS
check prd TOFU_STATE_PASSPHRASE ci TOFU_STATE_PASSPHRASE
check prd TOFU_STATE_PASSPHRASE ci-apply TOFU_STATE_PASSPHRASE
EOF
```

## 0. Freeze

From step 2 until step 5, nothing else may plan or apply. Merge nothing under
`terraform/**`, start no drift runs, and finish before the nightly drift at
03:30 Pacific (or disable `terraform-drift` for the duration).

## 1. Keep the old passphrases as `_PREVIOUS`

```sh
bash <<'EOF'
set -euo pipefail
d() { doppler secrets get "$2" -p tf-at-home -c "$1" --plain; }
d prd TOFU_STATE_PASSPHRASE | doppler secrets set TOFU_STATE_PASSPHRASE_PREVIOUS -p tf-at-home -c prd --no-interactive --silent >/dev/null
d prd TOFU_STATE_PASSPHRASE_LAPTOP | doppler secrets set TOFU_STATE_PASSPHRASE_LAPTOP_PREVIOUS -p tf-at-home -c prd --no-interactive --silent >/dev/null
d ci TOFU_STATE_PASSPHRASE | doppler secrets set TOFU_STATE_PASSPHRASE_PREVIOUS -p tf-at-home -c ci --no-interactive --silent >/dev/null
doppler secrets set TOFU_STATE_PASSPHRASE_PREVIOUS -p tf-at-home -c ci-apply --no-interactive --silent '${prd.TOFU_STATE_PASSPHRASE_PREVIOUS}' >/dev/null
EOF
```

Then run `check`. **All six lines must print `same`** before you go on.
Anything else (`DIFFERENT` or `ERROR`) means stop: nothing has changed yet.

## 2. Set the new passphrases

`ci-apply` follows prd through its reference. `ci` needs its own copy.

```sh
bash <<'EOF'
set -euo pipefail
openssl rand -base64 48 | tr -d '\n' | doppler secrets set TOFU_STATE_PASSPHRASE -p tf-at-home -c prd --no-interactive --silent >/dev/null
openssl rand -base64 48 | tr -d '\n' | doppler secrets set TOFU_STATE_PASSPHRASE_LAPTOP -p tf-at-home -c prd --no-interactive --silent >/dev/null
doppler secrets get TOFU_STATE_PASSPHRASE -p tf-at-home -c prd --plain | doppler secrets set TOFU_STATE_PASSPHRASE -p tf-at-home -c ci --no-interactive --silent >/dev/null
EOF
```

Then run `check` again. Lines 1 to 3 must print `DIFFERENT`, since the current
passphrases are now new. Lines 4 to 6 must print `same`: `_PREVIOUS` in
`ci-apply` still follows prd, and `ci` and `ci-apply` both have the new
passphrase. If `ci-apply` prints `DIFFERENT`, it holds a literal copy and not a
reference. Fix that before step 3, or the merge apply could write state
encrypted with the old passphrase.

Copy the new laptop passphrase into Bitwarden as a **new** entry. Keep the old
entry until step 5 has passed.

From here until step 3 merges, `main`'s code (which has no fallback yet) can't
read any state.

## 3. Merge the generation PR

Merge the PR that moves `main` to the next alias and `previous` to the old one
(see the table). Its `terraform-apply` run reads every state through the
fallback, and should report no changes.

## 4. Re-encrypt every stack

Pull main first (`git pull`), so `task` and the generated backends include the
fallback.

A state file is re-encrypted only when it is written. Applying a saved plan
writes the state back whenever it was read through the fallback, even when the
plan has no changes. For each stack in `task tf:list`, run a refresh-only plan,
read it (it records any drift into state), then apply exactly that plan:

```sh
task tf:plan STACK=<stack> -- -refresh-only -out=<absolute scratchpad path> <excludes>
task tf:apply STACK=<stack> -- <same path>
```

Delete each plan file afterwards. The excludes are for the records the laptop
can't read from Knot. Excluding them doesn't matter here, because the whole
state file is rewritten anyway:

- `dns`: `-exclude=dns_a_record_set.internal_apex -exclude=dns_a_record_set.internal_host -exclude=dns_cname_record.internal -exclude=dns_mx_record_set.internal -exclude=dns_ptr_record.internal -exclude=dns_txt_record_set.internal`
- `truenas`: `-exclude=dns_a_record_set.internal_nas`
- `clusters/mini`: `-exclude=dns_a_record_set.internal_api`
- `proxmox`: `-exclude=dns_a_record_set.vm -exclude=dns_ptr_record.vm`

## 5. Check, then remove the old passphrases

First, with the `_PREVIOUS` keys still in Doppler, plan every stack without the
fallback (with the same excludes as in step 4):

```sh
task tf:plan STACK=<stack> NO_PREVIOUS=true -- <excludes>
```

Any stack whose state still uses the old passphrase fails to decrypt here. Redo
step 4 for it. Once every stack plans, delete the old keys, `ci-apply`'s
reference first:

```sh
doppler secrets delete TOFU_STATE_PASSPHRASE_PREVIOUS -p tf-at-home -c ci-apply --yes --silent >/dev/null
doppler secrets delete TOFU_STATE_PASSPHRASE_PREVIOUS -p tf-at-home -c ci --yes --silent >/dev/null
doppler secrets delete TOFU_STATE_PASSPHRASE_PREVIOUS TOFU_STATE_PASSPHRASE_LAPTOP_PREVIOUS -p tf-at-home -c prd --yes --silent >/dev/null
```

`--silent >/dev/null` matters here: after a delete, the CLI prints the config's
remaining secrets.

Then start a drift run in CI. Once it passes, delete the old Bitwarden entry.
Doppler's version history and the weekly Doppler export still hold the old
values for a while.

Old state versions stay in the B2 history bucket (`rtrox-tofu-state-history`,
under a 90-day lock), still encrypted with the old passphrase. If you're
rotating because a passphrase leaked, also reissue every secret held in that
state.
