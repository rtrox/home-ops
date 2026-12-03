stack {
  name        = "proxmox"
  description = "proxmox"
  id          = "c17753ff-4224-4901-aa83-53af40872024"

  # vms.tf and records.tf read these; an inventory change must re-plan the stack.
  watch = [
    "/inventory/hosts.yaml",
    "/inventory/sites.yaml",
    "/inventory/group_vars/all.yaml",
  ]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  providers = ["cloudflare", "proxmox"]

  # The ACME plugin's DNS-01 token, made by foundation (pve_acme_token.tf): the
  # real token in prd and ci-apply, a placeholder in ci (plans skip the plugin).
  secret_vars = {
    pve_acme_cloudflare_token = { project = "tf-at-home", key = "CLOUDFLARE_PVE_ACME_TOKEN" }
  }
}
