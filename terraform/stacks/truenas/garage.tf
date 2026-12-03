# Garage v2 (S3 storage that replaces MinIO), a TrueNAS custom app on the main
# NAS: one node, replication factor 1 (migration P4-1). Buckets and keys are
# garage-store modules (duplicacy.tf here, mini's in clusters/mini), and the
# cluster layout isn't Terraform's: `server
# --single-node` lays the node out itself (the garagehq provider's
# `garage_node` fails on v2.6.0).
#
# The endpoint is http://s3.nas.rtrox.io:3900. The admin API (3903, which the
# garagehq provider uses, and /metrics) is published too; RPC (3901)
# stays inside the container. Both published ports are plain HTTP on every
# host address. The ingress app (nas_ingress.tf) also serves them over HTTPS,
# https://s3.nas.rtrox.io and https://garage-admin.nas.rtrox.io, reaching
# this app over its compose network (ix-garage_default). Consumers move to
# HTTPS one at a time (issue #2404, phase 2); then these publishes are dropped
# (phase 3).
#
# Two datasets, both prevent_destroy: the data on rusty (the HDD pool), the
# metadata (an LMDB database, which wants fast storage) on zippy (the SSD
# pool). MinIO's data lives in an ixVolume, which TrueNAS deletes with its app,
# hence a dataset of our own. The app mounts them as bind mounts, so removing
# the app never removes data (remove_ix_volumes stays at its default, false).
#
# **A plan that destroys or replaces truenas_dataset.garage_* is a mistake:**
# a change of `pool` or `name` is a replace, which prevent_destroy refuses.
#
# Secrets: the RPC secret (32 bytes, hex) and the metrics token are generated
# here, passed as environment variables (garage.toml has none) and written to
# Doppler hosts-at-home/prd. There is no admin token in the config: the admin
# API's tokens are made by hand with `garage admin-token create` (README.md),
# so the full one is never in this state, the compose or a Doppler config CI
# reads. The RPC secret and metrics token are in the compose, so also in this
# stack's state (encrypted; CI can read it, see README.md).
#
# Updating the compose is an in-place update (custom_compose). app_name,
# catalog_app, train and version force a replace; only app_name is set, so
# never rename the app.
# Plan after any Garage upgrade (a new image digest here), see README.md.

resource "truenas_dataset" "garage_data" {
  pool        = "rusty"
  name        = "garage"
  share_type  = "APPS"
  record_size = "1M" # objects are large; fewer, bigger records

  lifecycle {
    prevent_destroy = true
  }
}

resource "truenas_dataset" "garage_meta" {
  pool        = "zippy"
  name        = "garage-meta"
  share_type  = "APPS"
  record_size = "16K" # small records suit an LMDB database

  lifecycle {
    prevent_destroy = true
  }
}

# RPC secret: 32 bytes as 64 hex characters, what Garage requires.
# random_bytes, not random_id: random_id's attributes aren't sensitive, and its
# id (the secret in base64) is printed in plan and apply progress lines.
resource "random_bytes" "garage_rpc_secret" {
  length = 32
}

# No symbols in the tokens: Compose would treat a `$` as interpolation.

resource "random_password" "garage_metrics_token" {
  length  = 48
  special = false
}

locals {
  # renovate: datasource=docker
  garage_image = "dxflrs/garage:v2.6.0@sha256:4b5a318fc9fe2fbec5d3af590eeafe05d83492e6411266fa0b9e215c20264013"

  # No secrets: the RPC secret and the metrics token come from the environment.
  garage_toml = <<-EOT
    metadata_dir = "/var/lib/garage/meta"
    data_dir = "/var/lib/garage/data"
    db_engine = "lmdb"
    # One copy and no other node to repair from: fsync both, and snapshot the
    # metadata (Garage recommends it for LMDB; snapshots go in metadata_dir).
    metadata_fsync = true
    data_fsync = true
    metadata_auto_snapshot_interval = "6h"

    replication_factor = 1

    rpc_bind_addr = "[::]:3901"
    rpc_public_addr = "127.0.0.1:3901"

    [s3_api]
    s3_region = "garage"
    api_bind_addr = "[::]:3900"

    [admin]
    api_bind_addr = "[::]:3903"
  EOT

  garage_compose = {
    services = {
      garage = {
        image   = local.garage_image
        command = ["/garage", "server", "--single-node"]
        # The apps user, which the APPS dataset preset gives access to.
        user    = "568:568"
        restart = "unless-stopped"
        environment = {
          GARAGE_RPC_SECRET    = random_bytes.garage_rpc_secret.hex
          GARAGE_METRICS_TOKEN = sensitive(random_password.garage_metrics_token.result)
        }
        # Plain HTTP on every address, for consumers not yet on HTTPS; phase
        # 3 of #2404 drops both. The ingress app doesn't use them.
        ports = [
          "3900:3900",
          "3903:3903",
        ]
        volumes = [
          "${truenas_dataset.garage_meta.mount_point}:/var/lib/garage/meta",
          "${truenas_dataset.garage_data.mount_point}:/var/lib/garage/data",
        ]
        configs = [
          { source = "garage_toml", target = "/etc/garage.toml" },
        ]
      }
    }
    configs = {
      garage_toml = { content = local.garage_toml }
    }
  }
}

resource "truenas_app" "garage" {
  app_name       = "garage"
  custom_compose = yamlencode(local.garage_compose)

  depends_on = [
    truenas_dataset.garage_data,
    truenas_dataset.garage_meta,
  ]
}

# The S3 endpoint's name: s3.nas.rtrox.io -> the NAS's apps address
# (inventory app_address, so the NAS's move back to the house is an inventory
# edit, as in records.tf), where the ingress app (nas_ingress.tf) serves
# https://s3.nas.rtrox.io. Plain http://s3.nas.rtrox.io:3900 keeps working on
# that address too, since the ports below are published on every address.
resource "cloudflare_dns_record" "garage_s3" {
  zone_id = local.zone_id
  name    = local.nas_ingress_garage_s3_hostname
  type    = "A"
  content = local.nas_app_address
  comment = "Garage S3 API on the NAS"
  proxied = false
  ttl     = 1

  lifecycle {
    precondition {
      condition = (
        can(cidrhost("${local.nas_app_address}/32", 0)) &&
        !strcontains(coalesce(local.nas_app_address, ":"), ":")
      )
      error_message = "nas.rtrox.io has no valid IPv4 app_address in inventory/hosts.yaml."
    }
  }
}

resource "doppler_secret" "garage_rpc_secret" {
  provider = doppler.hosts_at_home_prd

  project = "hosts-at-home"
  config  = "prd"
  name    = "GARAGE_RPC_SECRET"
  value   = random_bytes.garage_rpc_secret.hex
}

resource "doppler_secret" "garage_metrics_token" {
  provider = doppler.hosts_at_home_prd

  project = "hosts-at-home"
  config  = "prd"
  name    = "GARAGE_METRICS_TOKEN"
  value   = random_password.garage_metrics_token.result
}
