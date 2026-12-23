# proton-mcp (github.com/rtrox/proton-mcp): the MCP server Claude uses to
# read and organize Proton Mail. Pocket ID issues its access tokens.
#
# The API is the token audience: a client that sends resource=<this URI> on
# /authorize gets a token whose aud contains it, and proton-mcp accepts only
# tokens with that audience, the scope "mail", an ML-DSA-65 signature and the
# owner's subject. Pocket ID's access tokens carry no client_id or azp claim,
# so the client is pinned here instead: only the client below has access to
# this API, and allow_cimd_clients stays false, so no other client (CIMD or
# registered) can get a token for this audience.
#
# Keep it that way: never add another pocketid_api_client_access for this API
# (or grant one in the Pocket ID UI). The provider can't list an API's
# clients, so neither a plan nor the nightly drift check would notice one
# added in the UI.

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

# The Claude connector's client (cluster-apps/mini/proton-mcp/proton-mcp/
# infra.yaml) acting for the signed-in user only: no client-credentials
# tokens (client_permissions unset).
resource "pocketid_api_client_access" "proton_mcp_claude" {
  api_id                     = pocketid_api.proton_mcp.id
  client_id                  = pocketid_client.infra["proton-mcp"].id
  user_delegated_permissions = ["mail"]
}
