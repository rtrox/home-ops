# NetBox's webhooks to the Kea reservation sync on ns3 and ns4 (issue #2886).
# A change to an IP address, interface, MAC address, device, VM or VM interface
# makes NetBox POST to the listener on each Pi (ansible roles/kea,
# kea-sync-webhook), which checks the signature and starts the sync; the sync
# re-reads NetBox and ignores the payload. The hourly drift check catches a
# missed hook (NetBox, its worker or a Pi down).
locals {
  # The Kea peers from the inventory (hosts.yaml, kept in step with NetBox for
  # Terraform), and the listener's port from the role's defaults, so neither is
  # written twice.
  kea_sync_peers = {
    for name, h in yamldecode(file("${path.module}/../../../inventory/hosts.yaml")).all.children.dns_apartment_pis.hosts :
    split(".", name)[0] => h.address
  }
  kea_sync_webhook_port = yamldecode(file("${path.module}/../../../ansible/roles/kea/defaults/main.yaml")).kea_sync_webhook_port

  # What a reservation is made of (tasks/netbox.yaml in the role): the tagged
  # IP, its interface and that interface's primary MAC, and the device or VM
  # whose status gates it.
  kea_sync_object_types = [
    "ipam.ipaddress",
    "dcim.interface",
    "dcim.macaddress",
    "dcim.device",
    "virtualization.vminterface",
    "virtualization.virtualmachine",
  ]
}

# The shared HMAC secret (X-Hook-Signature, HMAC-SHA512 of the body).
# Alphanumeric: the role checks its shape. Rotate with -replace (README); then
# re-apply Kea (ns4, then ns3) so the listeners read the new one.
resource "random_password" "kea_sync_webhook" {
  length      = 64
  special     = false
  min_numeric = 1
  min_upper   = 1
  min_lower   = 1
}

resource "doppler_secret" "kea_sync_webhook" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "KEA_SYNC_WEBHOOK_SECRET"
  value   = random_password.kea_sync_webhook.result
}

resource "netbox_webhook" "kea_sync" {
  for_each = local.kea_sync_peers

  lifecycle {
    precondition {
      condition     = length(local.kea_sync_peers) == 2 && can(tonumber(local.kea_sync_webhook_port))
      error_message = "Expected the two dns_apartment_pis hosts in inventory/hosts.yaml and a numeric kea_sync_webhook_port in the kea role's defaults."
    }
  }

  name              = "kea-reservation-sync-${each.key}"
  description       = "Starts the Kea reservation sync on ${each.key} (ansible roles/kea; managed by the netbox stack)"
  payload_url       = "http://${each.value}:${local.kea_sync_webhook_port}/"
  http_method       = "POST"
  http_content_type = "application/json"
  # The listener ignores the body, so it carries no object data: no names or
  # MACs cross the network in plain HTTP. Only the signature matters.
  body_template = "{\"event\": \"{{ event }}\", \"model\": \"{{ model }}\", \"timestamp\": \"{{ timestamp }}\"}"
  secret        = random_password.kea_sync_webhook.result
}

# One rule per webhook: a NetBox event rule runs one action.
resource "netbox_event_rule" "kea_sync" {
  for_each = local.kea_sync_peers

  name               = "kea-reservation-sync-${each.key}"
  description        = "Reservation inputs changed: tell Kea on ${each.key} to sync (managed by the netbox stack)"
  enabled            = true
  object_types       = local.kea_sync_object_types
  event_types        = ["object_created", "object_updated", "object_deleted"]
  action_type        = "webhook"
  action_object_type = "extras.webhook"
  action_object_id   = netbox_webhook.kea_sync[each.key].id
}
