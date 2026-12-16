# Rotating the state passphrase

Every stack's state and saved plans are encrypted with a passphrase
(`terraform/terramate.tm.hcl`): `TOFU_STATE_PASSPHRASE` for most stacks, and
`TOFU_STATE_PASSPHRASE_LAPTOP` for `laptop-only` ones (foundation, netbox).
Both live in Doppler `tf-at-home/prd`. `ci` holds its own copy of
`TOFU_STATE_PASSPHRASE`, and `ci-apply` holds a reference to prd's. Keep a
copy of the laptop one in Bitwarden: losing it makes foundation's and netbox's
state unreadable.

Rotation relies on a read-only fallback. `TF_VAR_state_passphrase_previous`
decrypts anything written with the old passphrase, and every write uses the
new one. `task tf:*` reads it from `TOFU_STATE_PASSPHRASE_PREVIOUS` (or
`TOFU_STATE_PASSPHRASE_LAPTOP_PREVIOUS` for laptop-only stacks), and CI reads
it from `TOFU_STATE_PASSPHRASE_PREVIOUS` in its own config. When none of these
is set, the fallback is the current passphrase, which changes nothing.

Never print a passphrase. Every step below pipes values between configs, so
nobody sees them.

## 1. Keep the old passphrases as `_PREVIOUS`

```sh
doppler secrets get TOFU_STATE_PASSPHRASE -p tf-at-home -c prd --plain | doppler secrets set TOFU_STATE_PASSPHRASE_PREVIOUS -p tf-at-home -c prd --silent >/dev/null
doppler secrets get TOFU_STATE_PASSPHRASE_LAPTOP -p tf-at-home -c prd --plain | doppler secrets set TOFU_STATE_PASSPHRASE_LAPTOP_PREVIOUS -p tf-at-home -c prd --silent >/dev/null
doppler secrets get TOFU_STATE_PASSPHRASE -p tf-at-home -c ci --plain | doppler secrets set TOFU_STATE_PASSPHRASE_PREVIOUS -p tf-at-home -c ci --silent >/dev/null
doppler secrets set TOFU_STATE_PASSPHRASE_PREVIOUS -p tf-at-home -c ci-apply --silent '${prd.TOFU_STATE_PASSPHRASE_PREVIOUS}' >/dev/null
```

## 2. Set the new passphrases

`ci-apply` follows prd through its reference. `ci` needs its own copy.

```sh
openssl rand -base64 48 | tr -d '\n' | doppler secrets set TOFU_STATE_PASSPHRASE -p tf-at-home -c prd --silent >/dev/null
openssl rand -base64 48 | tr -d '\n' | doppler secrets set TOFU_STATE_PASSPHRASE_LAPTOP -p tf-at-home -c prd --silent >/dev/null
doppler secrets get TOFU_STATE_PASSPHRASE -p tf-at-home -c prd --plain | doppler secrets set TOFU_STATE_PASSPHRASE -p tf-at-home -c ci --silent >/dev/null
```

Copy the new `TOFU_STATE_PASSPHRASE_LAPTOP` into Bitwarden from the Doppler
dashboard.

## 3. Re-encrypt every stack

A stack's state is re-encrypted only when its state is written again. For each
stack (`task tf:list`), run a refresh-only plan and apply it from the laptop:

```sh
task tf:plan STACK=<stack> -- -refresh-only -out=<absolute scratchpad path>
task tf:apply STACK=<stack> -- <same path>
```

Delete the plan file afterwards. Keep CI quiet while you do this: merge
nothing under `terraform/**`, and don't start drift runs.

## 4. Check, then drop the fallback

Delete the `_PREVIOUS` keys from all three configs: `ci-apply` first, since it
references prd, then `ci` and `prd`. Then plan every stack with
`task tf:plan STACK=<stack>`, and run a drift run in CI. A stack still
encrypted with the old passphrase fails to decrypt. If one does, put its
`_PREVIOUS` key back and redo step 3 for that stack.

Old state versions stay in the B2 history bucket (`rtrox-tofu-state-history`,
under a 90-day lock), still encrypted with the old passphrase. A rotation done
because a passphrase leaked therefore also needs every secret held in that
state reissued.
