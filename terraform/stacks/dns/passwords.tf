# Passwords for the DNS hosts, generated here and written to Doppler: Ansible
# reads ansible/prd (task ansible:*), and Blocky in mini reads the apartment's
# Valkey password from k8s-at-home/min-ci (secrets written by stacks CI plans
# live there, read through the doppler-ci store).
#
# They are in this stack's (encrypted) state, so state is the only other place
# they exist. Nothing here regenerates them by accident: ignore_changes = all
# means editing an argument never replaces one. Rotating is deliberate:
# from the laptop (CI has no -replace). The laptop can't read the internal
# zone (Knot refuses it), so plan with the five -exclude flags of the README's
# laptop recipe, then apply that plan file and delete it:
#   task tf:plan STACK=dns -- -replace=random_password.valkey_house \
#     -exclude=... -out=<absolute scratchpad path>
#   task tf:apply STACK=dns -- <the same path>
# There is no prevent_destroy, so -replace works.
#
# Rollout facts:
# - Blocky's Valkey is `required: false`, so a wrong password only loses the
#   shared cache and blocking state; DNS keeps answering.
# - While the two hosts of a pair (ns1/ns2, ns3/ns4) have different keepalived
#   passwords they ignore each other's IPv4 adverts. ns1/ns2's IPv6 ones have
#   no password and share a sync group, so the backup should stay backup (not
#   tested); ns3/ns4 have no IPv6 instance. Keep the gap short.
# - Hosts change only when the owner runs Ansible; dns-a2 (Blocky in mini)
#   switches by itself within an hour of the apply (its ExternalSecret's refresh).

# Alphanumeric only: Valkey's are quoted in valkey.conf and Blocky's YAML.
resource "random_password" "valkey_house" {
  length  = 40
  special = false

  lifecycle {
    ignore_changes = all
  }
}

resource "random_password" "valkey_apartment" {
  length  = 40
  special = false

  lifecycle {
    ignore_changes = all
  }
}

# VRRP's simple password auth uses only the first 8 characters.
resource "random_password" "keepalived_house" {
  length  = 8
  special = false

  lifecycle {
    ignore_changes = all
  }
}

# The apartment resolver Pis (ns3, ns4): their own Valkey and VRRP passwords.
resource "random_password" "valkey_apartment_pis" {
  length  = 40
  special = false

  lifecycle {
    ignore_changes = all
  }
}

resource "random_password" "keepalived_apartment" {
  length  = 8
  special = false

  lifecycle {
    ignore_changes = all
  }
}

# Basic auth on Kea's HTTP control sockets on ns3 and ns4 (roles/kea), which
# the HA peers use to reach each other. Alphanumeric: it goes into Kea's JSON
# config and an HTTP basic-auth header. Rotating it: re-apply ns4 then ns3 back
# to back; until both have it, each refuses the other's HA commands and HA
# falls back to partner-down after max-response-delay (60s).
resource "random_password" "kea_ha" {
  length  = 40
  special = false

  lifecycle {
    ignore_changes = all
  }
}

resource "doppler_secret" "valkey_house" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "VALKEY_HOUSE_PASSWORD"
  value   = random_password.valkey_house.result
}

resource "doppler_secret" "valkey_apartment" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "VALKEY_APARTMENT_PASSWORD"
  value   = random_password.valkey_apartment.result
}

resource "doppler_secret" "keepalived_house" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "KEEPALIVED_HOUSE_PASSWORD"
  value   = random_password.keepalived_house.result
}

resource "doppler_secret" "valkey_apartment_pis" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "VALKEY_APARTMENT_PIS_PASSWORD"
  value   = random_password.valkey_apartment_pis.result
}

resource "doppler_secret" "keepalived_apartment" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "KEEPALIVED_APARTMENT_PASSWORD"
  value   = random_password.keepalived_apartment.result
}

resource "doppler_secret" "kea_ha" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "KEA_HA_PASSWORD"
  value   = random_password.kea_ha.result
}

# dns-a2's copy, the JSON shape cluster-apps/mini/network/blocky reads.
resource "doppler_secret" "blocky_apartment" {
  provider = doppler.k8s_at_home_min_ci

  project = "k8s-at-home"
  config  = "min-ci"
  name    = "BLOCKY_APARTMENT"
  value   = jsonencode({ valkey_password = random_password.valkey_apartment.result })
}
