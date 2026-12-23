# proton-mcp (github.com/rtrox/proton-mcp): the MCP server AI apps use to
# read and organize Proton Mail. Pocket ID issues its access tokens.
#
# The API is the token audience: a client that sends resource=<this URI> on
# /authorize gets a token whose aud contains it, and proton-mcp accepts only
# tokens with that audience, the scope "mail", an ML-DSA-65 signature and the
# owner's subject. Pocket ID's access tokens carry no client_id or azp claim,
# so clients are pinned here instead (owner's decision, 2026-12-22): only the
# clients in local.proton_mcp_clients get an access grant, and
# allow_cimd_clients stays false, so no other client can get a token for
# this audience.
#
# Each app gets its own client, secret and grant, never a shared one, so each
# can be revoked alone: to add one, add an entry below (a small PR, merged
# with the owner's OK); to revoke one, remove its entry (a destroy, which CI
# holds for approval). Never grant access in the Pocket ID UI: the provider
# can't list an API's clients, so neither a plan nor the nightly drift check
# would notice a grant made there.
#
# A client for a work account (Claude for Work, say) puts this personal
# mailbox under that employer's workspace policies; the owner accepted that.

locals {
  # key: a short lowercase name, used in the Doppler key
  # PROTON_MCP_<KEY>_POCKETID_CLIENT (k8s-at-home/min-ci), where the owner
  # reads the id and secret to enter in the app's connector settings.
  proton_mcp_clients = {
    claude = {
      name = "Claude (Proton Mail)"
      # Both are Anthropic's documented callbacks for remote MCP connectors.
      callbacks = ["https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback"]
    }
  }
}

resource "pocketid_api" "proton_mcp" {
  name     = "Proton Mail (proton-mcp)"
  resource = "https://mail-mcp.rtrox.io/mcp"

  # Post-quantum signatures for this API only; every other app stays RS256.
  # Set here, not in the UI, so applies don't revert it.
  access_token_signing_alg = "ML-DSA-65"
  allow_cimd_clients       = false

  permissions = {
    mail = {
      name        = "Proton Mail"
      description = "Read and organize your Proton Mail: search, read, move to Archive or Trash, label, and save drafts. It cannot send or permanently delete mail."
      icon        = "letter"
    }
  }
}

# Set by Terraform, like infra.tf's clients. To rotate one:
#   task tf:plan STACK=clusters/mini-services -- -replace='random_password.proton_mcp_client["<key>"]' -out=<path>
# then enter the new secret in that app.
resource "random_password" "proton_mcp_client" {
  for_each = local.proton_mcp_clients

  length  = 48
  special = false
}

resource "pocketid_client" "proton_mcp" {
  for_each = local.proton_mcp_clients

  name                = each.value.name
  callback_urls       = each.value.callbacks
  is_public           = false
  client_secret       = random_password.proton_mcp_client[each.key].result
  pkce_enabled        = true
  device_code_enabled = false # Pocket ID enables it on new clients; not needed here
  allowed_user_groups = [pocketid_group.this["admins"].id]
}

# Acting for the signed-in user only: no client-credentials tokens
# (client_permissions unset).
resource "pocketid_api_client_access" "proton_mcp" {
  for_each = local.proton_mcp_clients

  api_id                     = pocketid_api.proton_mcp.id
  client_id                  = pocketid_client.proton_mcp[each.key].id
  user_delegated_permissions = ["mail"]
}

resource "doppler_secret" "proton_mcp_client" {
  for_each = local.proton_mcp_clients

  provider = doppler.k8s_at_home_min_ci

  project = "k8s-at-home"
  config  = "min-ci"
  name    = "PROTON_MCP_${upper(each.key)}_POCKETID_CLIENT"
  value = jsonencode({
    client_id     = pocketid_client.proton_mcp[each.key].id
    client_secret = pocketid_client.proton_mcp[each.key].client_secret
  })

  # Never write an empty id or secret over a live Doppler value.
  lifecycle {
    precondition {
      condition = (
        try(length(pocketid_client.proton_mcp[each.key].id) > 0, false) &&
        try(length(pocketid_client.proton_mcp[each.key].client_secret) > 0, false)
      )
      error_message = "pocket-id has no client secret for proton-mcp client ${each.key}. Not writing it to Doppler."
    }
  }
}

# Keys must stay simple (they become Doppler key names and for_each keys),
# and no infra.yaml app or hand-written client in infra.tf may write the same
# Doppler key (one named proton-mcp-claude would).
resource "terraform_data" "proton_mcp_checks" {
  lifecycle {
    precondition {
      condition = length(setintersection(
        [for k in keys(local.proton_mcp_clients) : "PROTON_MCP_${upper(k)}"],
        setunion(
          [for app in keys(local.infra_oidc_clients) : upper(replace(app, "-", "_"))],
          local.infra_hand_written_keys,
        ),
      )) == 0
      error_message = "An infra.yaml app or hand-written client would write the same Doppler key as a proton_mcp_clients entry."
    }
    precondition {
      condition     = alltrue([for k in keys(local.proton_mcp_clients) : can(regex("^[a-z][a-z0-9]*$", k))])
      error_message = "proton_mcp_clients keys must be lowercase letters and digits."
    }
  }
}
