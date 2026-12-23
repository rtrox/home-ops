stack {
  name        = "proxmox"
  description = "proxmox"
  id          = "c17753ff-4224-4901-aa83-53af40872024"

  # Applied by CI on merge, and ALWAYS gated: any change waits for the owner's
  # approval in tofu-apply-gated (ci-apply-gated). A change to the runner's own
  # VM is never applied by CI (the apply job refuses it): do that from the
  # laptop. PR plans and nightly drift use the read-only ci-plan token and skip
  # the ACME plugin (ci-plan-exclude.txt); the post-merge plan-full job and the
  # apply job plan the full stack with the ci-apply token (terraform-apply.yaml).
  # The VMs' NetBox entries (netbox.tf) are planned everywhere, with the
  # view-only proxmox-stack-plan token in ci.
  tags = ["ci-apply", "ci-apply-gated"]

  # vms.tf reads these; an inventory change must re-plan the stack.
  watch = [
    "/inventory/hosts.yaml",
    "/inventory/sites.yaml",
    "/inventory/group_vars/all.yaml",
  ]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  # dns: the VMs' internal records (dns.tf), over RFC 2136.
  providers = ["dns", "netbox", "proxmox"]

  # NetBox (netbox.tf): the proxmox-stack token (write in prd and ci-apply,
  # view only in ci), not the owner's admin token the netbox stack uses.
  provider_keys = { netbox = "NETBOX_PROXMOX_STACK_TOKEN" }

  # The ACME plugin's DNS-01 token, made by foundation (pve_acme_token.tf): the
  # real token in prd and ci-apply, a placeholder in ci (plans skip the plugin).
  secret_vars = {
    pve_acme_cloudflare_token = { project = "tf-at-home", key = "CLOUDFLARE_PVE_ACME_TOKEN" }
  }
}
