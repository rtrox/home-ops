# The Proxmox ACME Cloudflare token is minted by the foundation stack now
# (foundation's pve_acme_token.tf), so this stack holds no token-creating
# permission. Forget the old token and its rotation here, never destroy: the
# plugin keeps using it until the next apply puts the new one in, and the old
# token is deleted by hand in Cloudflare afterwards (or just expires).
removed {
  from = cloudflare_api_token.pve_acme

  lifecycle {
    destroy = false
  }
}

removed {
  from = time_rotating.pve_acme_token

  lifecycle {
    destroy = false
  }
}
