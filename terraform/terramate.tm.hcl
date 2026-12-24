# Stack tags (`tags = [...]` in stack.tm.hcl) the CI workflows honour:
#   laptop-only  CI never plans, applies or drift-checks it (it needs the
#                owner's personal Doppler token); PRs just say to use the laptop.
#   ci-skip      CI never plans, applies or drift-checks it either, but unlike
#                laptop-only it keeps the shared state passphrase: for a stack
#                CI can't plan yet (e.g. while it moves in, before CI has its
#                credentials). Dropping the tag later needs no re-encryption.
#   ci-apply     opt-in: terraform-apply.yaml applies it on merge to main.
#                Approval is dynamic unless the stack is also tagged
#                `ci-apply-gated`: a plan with any destroy, replace, forget or
#                TF_GATE_ON_CREATE create waits in `tofu-apply-gated`, and so
#                does any plan with changes in a stack the merge didn't change
#                (NetBox, drift; .md files don't count); any other applies at
#                once in `tofu-apply` (terraform-apply.yaml header).
#
# State: one R2 bucket, one key per stack. The endpoint and credentials are NOT
# here: they come from Doppler (R2_STATE_READWRITE) as AWS_ENDPOINT_URL_S3,
# AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, set by task tf:*.
globals "backend" {
  bucket = "tofu-state"
  region = "auto"
}

generate_hcl "_backend.tf" {
  content {
    terraform {
      # OpenTofu; the exact version is pinned in .mise.toml.
      required_version = "~> 1.13"

      backend "s3" {
        bucket       = global.backend.bucket
        key          = "${tm_trimprefix(terramate.stack.path.absolute, "/terraform/")}/terraform.tfstate"
        region       = global.backend.region
        use_lockfile = true

        # R2 speaks S3 but isn't AWS: skip the AWS-only checks.
        use_path_style              = true
        skip_credentials_validation = true
        skip_region_validation      = true
        skip_requesting_account_id  = true
        skip_metadata_api_check     = true
        skip_s3_checksum            = true
      }

      # Every stack's state and plans are encrypted. The passphrase comes from
      # Doppler (TOFU_STATE_PASSPHRASE) as TF_VAR_state_passphrase.
      #
      # Rotation (runbook: docs/STATE_PASSPHRASE.md): OpenTofu keeps each key
      # provider's salt in the state under its alias, and only the primary
      # writes one. So `main` writes under the current generation's alias, and
      # `previous`, a read-only fallback with TF_VAR_state_passphrase_previous
      # (Doppler TOFU_STATE_PASSPHRASE_PREVIOUS, or _LAPTOP_PREVIOUS for
      # laptop-only stacks), reads the generation before it. Aliases are
      # literal strings, so each rotation bumps both in a PR merged mid-runbook:
      #   generation 1: key_provider.pbkdf2.main (OpenTofu's default, no alias)
      #   generation 2: state-key-2 (current)
      # Unset, the previous passphrase is the current one.
      encryption {
        key_provider "pbkdf2" "main" {
          passphrase               = var.state_passphrase
          encrypted_metadata_alias = "state-key-2"
        }
        key_provider "pbkdf2" "previous" {
          passphrase               = var.state_passphrase_previous != "" ? var.state_passphrase_previous : var.state_passphrase
          encrypted_metadata_alias = "key_provider.pbkdf2.main"
        }
        method "aes_gcm" "main" {
          keys = key_provider.pbkdf2.main
        }
        method "aes_gcm" "previous" {
          keys = key_provider.pbkdf2.previous
        }
        state {
          method   = method.aes_gcm.main
          enforced = true
          fallback {
            method = method.aes_gcm.previous
          }
        }
        plan {
          method   = method.aes_gcm.main
          enforced = true
          fallback {
            method = method.aes_gcm.previous
          }
        }
      }
    }

    # Ephemeral: kept out of saved plans and `tofu show -json` output.
    variable "state_passphrase" {
      type      = string
      sensitive = true
      ephemeral = true
    }

    variable "state_passphrase_previous" {
      type      = string
      sensitive = true
      ephemeral = true
      default   = ""
    }
  }
}

# Providers. Each stack lists what it needs in its stack.tm.hcl globals
# (providers, doppler_writes, secret_vars); these are the defaults and lookup
# tables. Versions are NOT generated: each stack pins them in its own
# versions.tf, so Renovate's terraform manager can bump them and their lock
# files.
#
# Credentials never go through a `data "doppler_secrets"` source: a data source
# is stored in state, which would put a whole Doppler config in every stack's
# state (and CI's plan job can decrypt state). Instead the wrapper (task
# tf:*) and CI read just the keys listed in the generated _provider_env.json
# and export them as environment variables: each provider's standard one, or
# TF_VAR_<name> for the sensitive variables below.
globals {
  providers      = []
  doppler_writes = []

  # Doppler configs whose last resource was just deleted from config: the alias
  # must stay for the apply that destroys it (a removed resource is destroyed
  # through the provider configured here). They get the same alias and token
  # variable as doppler_writes, in _providers_retiring.tf with a tflint ignore
  # (nothing uses the alias any more). Remove the entry, and regenerate, in the
  # PR after that apply.
  doppler_writes_retiring = []

  # Extra secrets a stack reads, as sensitive variables. Name -> where it lives:
  #   secret_vars = { cloudflare_user_id = { project = "tf-at-home", key = "CLOUDFLARE_USER_ID" } }
  # generates `variable "cloudflare_user_id"` and exports TF_VAR_cloudflare_user_id.
  # Only the keys named here are read. Unless the stack is laptop-only, CI
  # needs them in its `ci` (and `ci-apply`) config.
  secret_vars = {}

  # Per-stack credential keys: provider name -> the Doppler key to read instead
  # of that provider's default in provider_env, so a stack gets its own scoped
  # token rather than the shared one:
  #   provider_keys = { cloudflare = "CLOUDFLARE_DNS_TOKEN" }
  # Only `key` is replaced; env and project stay, and a provider with several
  # provider_env rows gets the same key on each. Every name must be in the
  # stack's `providers` (asserted below), or it would silently fall back to the
  # shared key. The key must exist in tf-at-home/prd, tf-at-home/ci (a
  # read-only token; not needed for laptop-only stacks) and, for a ci-apply
  # stack, tf-at-home/ci-apply. Foundation creates these tokens.
  provider_keys = {}

  # Only the foundation stack sets this: it gets _doppler_write_tokens.tf.
  manages_doppler_write_tokens = false

  # Doppler config -> the tf-at-home secret holding its write token. (Renamed
  # with the Doppler projects after phase 4.)
  #
  # The foundation stack creates one read/write service token per entry and
  # writes it to that secret (in tf-at-home/prd), so a config Terraform writes
  # to is one line here. None for tf-at-home: only laptop-only stacks (foundation,
  # netbox) write there, with the owner's token. terraform-record's MinIO stack reads the same secret names
  # until phase 4 removes it.
  #
  # NOTE for CI: a stack with doppler_writes needs these same key names in
  # tf-at-home/ci (and ci-apply), holding tokens it can use; the proxmox stack
  # has none.
  doppler_write_tokens = {
    "hosts-at-home/prd"  = "DOPPLER_TRUENAS_WRITE_TOKEN"
    "k8s-at-home/min"    = "DOPPLER_MINI_WRITE_TOKEN"
    "k8s-at-home/min-ci" = "DOPPLER_MINI_CI_WRITE_TOKEN"
    "ansible/prd"        = "DOPPLER_ANSIBLE_WRITE_TOKEN"
  }

  # Provider -> the standard environment variable carrying its credential, and
  # the Doppler project/key it is read from (config: prd on the laptop, ci or
  # ci-apply in CI, selected by the token).
  provider_env = {
    # prd: the B2 provider key `terraform-backblaze`, made by hand: every
    # capability except bypassGovernance (though its writeKeys could mint a key
    # with it). ci: the hand-made read-only home-ops-ci-plan-readonly.
    # ci-apply: foundation's home-ops-ci-apply-<date> (b2_keys.tf), bucket
    # settings only, no key creation: only foundation (laptop-only) creates B2
    # keys. Its two rows mean provider_keys can't give a stack its own B2 key
    # yet (it would put the same Doppler key in both variables).
    backblaze = [
      { env = "B2_APPLICATION_KEY_ID", project = "tf-at-home", key = "BACKBLAZE_APPLICATION_KEY_ID" },
      { env = "B2_APPLICATION_KEY", project = "tf-at-home", key = "BACKBLAZE_APPLICATION_KEY" },
    ]
    # default key is prd-only (foundation); CI-planned stacks must set provider_keys
    cloudflare = [
      { env = "CLOUDFLARE_API_TOKEN", project = "tf-at-home", key = "CLOUDFLARE_TERRAFORM_TOKEN" },
    ]
    # A fine-grained PAT limited to home-ops (foundation only; laptop-only).
    github = [
      { env = "GITHUB_TOKEN", project = "tf-at-home", key = "GITHUB_TERRAFORM_TOKEN" },
    ]
    # A pocket-id API key, made by hand in pocket-id's account settings (API
    # Keys). prd (the laptop) holds a full-scope key; tf-at-home/ci read
    # scopes only (users, groups, clients, claim mappings, APIs, configuration,
    # audit log) and ci-apply read and write on users, groups, clients, claim
    # mappings and configuration, so CI can plan and apply
    # clusters/mini-services. Neither has admin-access:write or account:*.
    pocketid = [
      { env = "POCKETID_API_TOKEN", project = "tf-at-home", key = "POCKETID_API_TOKEN" },
    ]
    # TrueNAS API keys, made by hand (Credentials > Users > Add API Key): the
    # user terraform (Local Administrator) in prd and ci-apply, terraform-ro
    # (Read-Only Administrator) in ci. API keys used over plain HTTP are revoked.
    # TRUENAS_USERNAME is the key's owner (terraform / terraform-ro; ci-apply
    # references prd's): provider 3.x logs in with both.
    truenas = [
      { env = "TRUENAS_API_KEY", project = "tf-at-home", key = "TRUENAS_API_KEY" },
      { env = "TRUENAS_USERNAME", project = "tf-at-home", key = "TRUENAS_USERNAME" },
    ]
    # The internal zone's TSIG key (hashicorp/dns reads these three itself),
    # generated by foundation (tsig_keys.tf): the `tf-apply.` key (update, from
    # the CI runner) in prd and ci-apply, `tf-plan.` (signed reads only) in ci.
    # The key name is an FQDN, so it ends in a dot. The server isn't secret and
    # is set in the generated provider block (dns_primary_address).
    dns = [
      { env = "DNS_UPDATE_KEYNAME", project = "tf-at-home", key = "DNS_UPDATE_KEYNAME" },
      { env = "DNS_UPDATE_KEYALGORITHM", project = "tf-at-home", key = "DNS_UPDATE_KEYALGORITHM" },
      { env = "DNS_UPDATE_KEYSECRET", project = "tf-at-home", key = "DNS_UPDATE_KEYSECRET" },
    ]
    # The Garage admin token, made by hand with `garage admin-token create`
    # (truenas README): the full-scope token in prd (ci-apply references it),
    # a read-only scoped one (GetBucketInfo, GetKeyInfo) in ci. The garage
    # provider (arsolitt/garagehq) has no environment variable for it, only a
    # `token` attribute, so it goes in as the sensitive variable
    # garage_admin_token (declared in the generated _providers.tf).
    garage = [
      { env = "TF_VAR_garage_admin_token", project = "tf-at-home", key = "GARAGE_ADMIN_TOKEN" },
    ]
    # NetBox (e-breuninger/netbox) reads NETBOX_API_TOKEN itself. The default key
    # is the owner's admin token in prd (made by hand in the NetBox UI), used by
    # the laptop-only netbox stack, which has no ci copy. A CI-planned stack sets
    # provider_keys = { netbox = "NETBOX_NETWORK_STACK_TOKEN" }: that key exists in
    # tf-at-home prd and ci-apply (write, network-stack user) and ci (view only,
    # network-stack-plan user), all written by the netbox stack, so no extra row
    # is needed.
    netbox = [
      { env = "NETBOX_API_TOKEN", project = "tf-at-home", key = "NETBOX_WRITE_TOKEN" },
    ]
    # The DigitalOcean provider reads DIGITALOCEAN_TOKEN itself: a read-scope
    # token in ci; in ci-apply and prd a custom-scoped write token (network
    # stack README).
    digitalocean = [
      { env = "DIGITALOCEAN_TOKEN", project = "tf-at-home", key = "DIGITALOCEAN_TOKEN" },
    ]
    # RouterOS has no environment variable per router, so ROUTEROS_TF_PLAN (JSON
    # {"apartment": "<password>", "house": "<password>"}, the read-only
    # `tf-plan` user on each router) goes in as the sensitive variable
    # routeros_tf_plan (declared in the generated _providers.tf).
    routeros = [
      { env = "TF_VAR_routeros_tf_plan", project = "tf-at-home", key = "ROUTEROS_TF_PLAN" },
    ]
    # The healthchecksio provider (kristofferahl/healthchecksio) reads
    # HEALTHCHECKSIO_API_KEY itself. A read-write key in prd, ci and ci-apply
    # (owner's decision): the read-only key can't see ping URLs or channels, so
    # CI's plan job, which runs on PRs, holds a key that can also write checks
    # (observability README, "The ci key").
    healthchecksio = [
      { env = "HEALTHCHECKSIO_API_KEY", project = "tf-at-home", key = "HEALTHCHECKSIO_API_KEY" },
    ]
    # The token is written to hosts-at-home by the Ansible proxmox role.
    proxmox = [
      { env = "PROXMOX_VE_API_TOKEN", project = "hosts-at-home", key = "PVE_TERRAFORM_API_TOKEN" },
    ]
  }

  # Provider -> credentials read ONLY for applies, same row shape as
  # provider_env, generated into _apply_env.json (a stack with no such provider
  # gets no file). Plans never read them: tf-ci.sh's tf_export_apply_env and
  # `task tf:apply` export them just before `tofu apply`, so a plan (PRs,
  # drift, `task tf:plan`) never needs the key, and tf-at-home/ci never holds it.
  # The variables they feed are ephemeral, so a saved plan (made with the plan
  # credentials) doesn't carry them and the apply reads them fresh.
  provider_apply_env = {
    # ROUTEROS_TF_APPLY: JSON {"apartment": "<password>"}, the `tf-apply` write
    # user on each router, in tf-at-home prd and ci-apply only. Router applies
    # are guarded (network README, "The guard").
    routeros = [
      { env = "TF_VAR_routeros_tf_apply", project = "tf-at-home", key = "ROUTEROS_TF_APPLY" },
    ]
  }

  # The internal zone's hidden Knot primary: the hashicorp/dns provider's update
  # server, read from inventory/hosts.yaml (host knot-primary.rtrox.io) so a
  # renumbering is one edit there. Terramate's root is the repository root.
  dns_primary_address = tm_yamldecode(tm_file("${terramate.root.path.fs.absolute}/inventory/hosts.yaml")).all.children.dns_primary.hosts["knot-primary.rtrox.io"].address

  # The GitHub account that owns the repositories the github provider manages.
  github_owner = "rtrox"

  pocketid_base_url = "https://auth.rtrox.io"

  # NetBox's own API (the netbox stack). When NetBox moves to a Pi, this is the
  # only line that changes.
  netbox_url = "https://netbox.rtrox.io"

  proxmox_endpoint = "https://pve.rtrox.io:8006/"

  # Each router's REST API (RouterOS 7, HTTPS), at its management VLAN's router
  # address in the inventory (the house's confirmed Dec 14, 2026). The `house`
  # provider alias comes with the first house import (see the routeros provider below).
  routeros_apartment_host = tm_yamldecode(tm_file("${terramate.root.path.fs.absolute}/inventory/sites.yaml")).sites.apartment.vlans.management.router
  routeros_house_host     = tm_yamldecode(tm_file("${terramate.root.path.fs.absolute}/inventory/sites.yaml")).sites.house.vlans.management.router

  # HTTPS only: TrueNAS revokes an API key sent over plain HTTP.
  truenas_url = "https://nas.rtrox.io"

  # Garage's admin API, over HTTPS through the NAS ingress (Traefik on the
  # NAS's app address; #2404 phase 2), so the token no longer crosses the LAN
  # in clear. The CI runner's job firewall allows app_address:443
  # (github_runner_allowed_lan).
  garage_admin_host   = "garage-admin.nas.rtrox.io"
  garage_admin_scheme = "https"
}

assert {
  assertion = tm_alltrue([for p in tm_keys(global.provider_keys) : tm_contains(global.providers, p)])
  message   = "provider_keys names a provider that isn't in this stack's providers (typo?); it would be ignored and the shared key used."
}

# The credential mapping the laptop wrapper and CI read: [{env, project, key}].
generate_file "_provider_env.json" {
  content = "${tm_jsonencode(tm_concat(
    tm_flatten([for p in global.providers : [
      for r in global.provider_env[p] : tm_try(
        { env = r.env, project = r.project, key = global.provider_keys[p] },
        r,
      )
    ]]),
    [for d in tm_concat(global.doppler_writes, global.doppler_writes_retiring) : {
      env     = "TF_VAR_doppler_write_token_${tm_replace(tm_replace(d, "-", "_"), "/", "_")}"
      project = "tf-at-home"
      key     = global.doppler_write_tokens[d]
    }],
    [for n, v in global.secret_vars : {
      env     = "TF_VAR_${n}"
      project = v.project
      key     = v.key
    }],
  ))}\n"
}

# The apply-only credential mapping (provider_apply_env), same shape. Only
# stacks with such a provider get the file; only the apply paths read it.
generate_file "_apply_env.json" {
  condition = tm_length(tm_flatten([for p in global.providers : tm_try(global.provider_apply_env[p], [])])) > 0

  content = "${tm_jsonencode(tm_flatten([for p in global.providers : tm_try(global.provider_apply_env[p], [])]))}\n"
}

# What .github/scripts/routeros-guard.py arms before a router apply: each
# router site the stack's provider aliases reach, its REST URL (from the
# inventory), the CA file (relative to the stack), the write user and the
# environment variable holding the JSON of passwords by site. The `house` site
# joins with its provider alias.
generate_file "_routeros_guard.json" {
  condition = tm_contains(global.providers, "routeros")

  content = "${tm_jsonencode({
    sites = {
      apartment = {
        url          = "https://${global.routeros_apartment_host}"
        ca           = "routeros-ca/apartment.pem"
        user         = "tf-apply"
        password_env = "TF_VAR_routeros_tf_apply"
      }
    }
  })}\n"
}

# See doppler_writes_retiring above. Raw text, since an HCL generator can't
# carry the tflint annotation comment.
generate_file "_providers_retiring.tf" {
  condition = tm_length(global.doppler_writes_retiring) > 0
  content = "// TERRAMATE: GENERATED AUTOMATICALLY DO NOT EDIT\n\n${tm_join("", [for d in global.doppler_writes_retiring :
    <<-EOT
    variable "doppler_write_token_${tm_replace(tm_replace(d, "-", "_"), "/", "_")}" {
      sensitive = true
      type      = string
    }

    # tflint-ignore: terraform_unused_declarations
    provider "doppler" {
      alias         = "${tm_replace(tm_replace(d, "-", "_"), "/", "_")}"
      doppler_token = var.doppler_write_token_${tm_replace(tm_replace(d, "-", "_"), "/", "_")}
    }
    EOT
  ])}"
}

generate_hcl "_providers.tf" {
  content {
    # Reads DOPPLER_TOKEN from the environment (the CLI token on the laptop,
    # a scoped service token in CI). Only used by stacks that write secrets.
    provider "doppler" {}

    # One alias per Doppler config the stack writes to, e.g. hosts-at-home/prd
    # becomes provider = doppler.hosts_at_home_prd. Its token is a sensitive
    # variable fed from the environment (see _provider_env.json).
    tm_dynamic "variable" {
      for_each = global.doppler_writes
      labels   = ["doppler_write_token_${tm_replace(tm_replace(variable.value, "-", "_"), "/", "_")}"]
      attributes = {
        type      = tm_hcl_expression("string")
        sensitive = true
      }
    }

    tm_dynamic "provider" {
      for_each = global.doppler_writes
      labels   = ["doppler"]
      attributes = {
        alias         = tm_replace(tm_replace(provider.value, "-", "_"), "/", "_")
        doppler_token = tm_hcl_expression("var.doppler_write_token_${tm_replace(tm_replace(provider.value, "-", "_"), "/", "_")}")
      }
    }

    tm_dynamic "variable" {
      for_each = global.secret_vars
      labels   = [variable.key]
      attributes = {
        type      = tm_hcl_expression("string")
        sensitive = true
      }
    }

    # The cloudflare provider reads CLOUDFLARE_API_TOKEN itself.
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "cloudflare") ? [1] : []
      labels   = ["cloudflare"]
      content {}
    }

    # The github provider reads GITHUB_TOKEN itself.
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "github") ? [1] : []
      labels   = ["github"]
      attributes = {
        owner = global.github_owner
      }
    }

    # The b2 provider (Backblaze/b2) reads B2_APPLICATION_KEY_ID and
    # B2_APPLICATION_KEY itself. A stack lists it as "backblaze".
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "backblaze") ? [1] : []
      labels   = ["b2"]
      content {}
    }

    # The pocketid provider (pocket-id/pocketid) reads POCKETID_API_TOKEN itself.
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "pocketid") ? [1] : []
      labels   = ["pocketid"]
      attributes = {
        base_url = global.pocketid_base_url
      }
    }

    # The truenas provider (PjSalty/truenas) reads TRUENAS_API_KEY and
    # TRUENAS_USERNAME itself.
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "truenas") ? [1] : []
      labels   = ["truenas"]
      attributes = {
        url = global.truenas_url
      }
    }

    # The garage provider (arsolitt/garagehq, from registry.terraform.io) takes
    # the admin token as an attribute only. A stack lists it as "garage".
    tm_dynamic "variable" {
      for_each = tm_contains(global.providers, "garage") ? [1] : []
      labels   = ["garage_admin_token"]
      attributes = {
        type      = tm_hcl_expression("string")
        sensitive = true
      }
    }

    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "garage") ? [1] : []
      labels   = ["garage"]
      attributes = {
        host   = global.garage_admin_host
        scheme = global.garage_admin_scheme
        token  = tm_hcl_expression("var.garage_admin_token")
      }
    }

    # The dns provider (hashicorp/dns, RFC 2136 + TSIG) reads the key from
    # DNS_UPDATE_KEYNAME, _KEYALGORITHM and _KEYSECRET itself: each field of the
    # update block falls back to its environment variable (checked in the
    # provider's source, v3.6.2). Only the server is set here, as it isn't
    # secret. Transport is the default, udp (retrying over tcp when truncated).
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "dns") ? [1] : []
      labels   = ["dns"]
      content {
        update {
          server = global.dns_primary_address
        }
      }
    }

    # The netbox provider (e-breuninger/netbox) reads NETBOX_API_TOKEN itself.
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "netbox") ? [1] : []
      labels   = ["netbox"]
      attributes = {
        server_url = global.netbox_url
      }
    }

    # The digitalocean provider reads DIGITALOCEAN_TOKEN itself.
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "digitalocean") ? [1] : []
      labels   = ["digitalocean"]
      content {}
    }

    # The routeros provider (terraform-routeros/routeros) takes the credentials
    # as attributes; ROUTEROS_TF_PLAN and ROUTEROS_TF_APPLY are JSON objects of
    # passwords by site. Plans log in as the read-only `tf-plan`; applies as
    # `tf-apply`, whose password only the apply paths export
    # (provider_apply_env). Both variables are ephemeral: a saved plan doesn't
    # store them, so `tofu apply <plan>` re-reads them from the environment and
    # the provider is configured with tf-apply even though tf-plan made the
    # plan (checked on OpenTofu 1.13: an ephemeral variable unset at plan time
    # may be set at apply). Every router apply is guarded by an auto-revert
    # (routeros-guard.py; network README).
    # TLS: the provider can verify against a CA file (`ca_certificate`) or skip
    # verification (`insecure`); it has no fingerprint pinning. Each router has
    # its own small CA that signs its rest-api certificate (with the management
    # IP in the SANs); that CA (public) is committed as routeros-ca/<site>.pem in
    # the stack and is the only trusted root. `insecure` stays false.
    #
    # This is the `apartment` alias (every router resource sets `provider =
    # routeros.apartment`). The `house` alias comes with the first house import:
    # tflint flags an unused alias, so it isn't declared before a resource uses it.
    tm_dynamic "variable" {
      for_each = tm_contains(global.providers, "routeros") ? [1] : []
      labels   = ["routeros_tf_plan"]
      attributes = {
        type      = tm_hcl_expression("string")
        sensitive = true
        ephemeral = true
      }
    }

    # Unset (null) in every plan; set only by the apply paths.
    tm_dynamic "variable" {
      for_each = tm_contains(global.providers, "routeros") ? [1] : []
      labels   = ["routeros_tf_apply"]
      attributes = {
        type      = tm_hcl_expression("string")
        sensitive = true
        ephemeral = true
        default   = null
      }
    }

    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "routeros") ? [1] : []
      labels   = ["routeros"]
      attributes = {
        alias          = "apartment"
        hosturl        = "https://${global.routeros_apartment_host}"
        username       = tm_hcl_expression("var.routeros_tf_apply == null ? \"tf-plan\" : \"tf-apply\"")
        password       = tm_hcl_expression("jsondecode(var.routeros_tf_apply == null ? var.routeros_tf_plan : var.routeros_tf_apply)[\"apartment\"]")
        ca_certificate = tm_hcl_expression("\"$${path.module}/routeros-ca/apartment.pem\"")
        insecure       = false
      }
    }

    # The healthchecksio provider reads HEALTHCHECKSIO_API_KEY itself.
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "healthchecksio") ? [1] : []
      labels   = ["healthchecksio"]
      content {}
    }

    # The proxmox provider reads PROXMOX_VE_API_TOKEN itself.
    tm_dynamic "provider" {
      for_each = tm_contains(global.providers, "proxmox") ? [1] : []
      labels   = ["proxmox"]
      attributes = {
        endpoint = global.proxmox_endpoint
      }
    }
  }
}

# The write-token table above, as a local, for the stack that creates the
# tokens (foundation). One list, so the providers other stacks generate and the
# tokens foundation creates can't drift apart.
generate_hcl "_doppler_write_tokens.tf" {
  condition = global.manages_doppler_write_tokens

  content {
    locals {
      doppler_write_tokens = global.doppler_write_tokens
    }
  }
}
