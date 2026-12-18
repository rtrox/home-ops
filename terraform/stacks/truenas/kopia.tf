# Kopia repository server, a TrueNAS custom app on the main NAS next
# to Garage: the central server desktop backups connect to, replacing
# Duplicacy. Off-site copy: kopia_offsite.tf; monitoring is a metrics scrape and a
# blackbox probe (README.md, "Monitoring").
#
# One container, `kopia server start` on :51515 (HTTPS and gRPC), not
# published on the host. The NAS ingress app (nas_ingress.tf, Traefik) joins
# this app's compose network (ix-kopia_default) and serves it as
# https://kopia.nas.rtrox.io on the NAS's apps address, with a Let's Encrypt
# certificate, so clients need no certificate fingerprint. Kopia's Prometheus
# metrics (:51516, plain HTTP) are published on the apps address.
#
# Kopia's docs only show nginx in front (`grpc_pass grpcs://`); Traefik to
# Kopia over gRPC is untested here, the first thing to prove after the apply.
#
# The repository is Garage bucket `kopia-v2` (its key below, KOPIA_LOCAL_BUCKET).
# v2 (Dec 2026) is a new repository with a new password: the first one's
# password was in state copies encrypted with an exposed passphrase
# (HCSEC-2026-64), and Kopia never changes a repository's master key. The v1
# bucket, key and password stay, unused, until they're cleaned out (#2899).
# The container only ever CONNECTS to it, never creates it: the owner creates
# it once by hand (README.md). Creating on a failed connect could start a
# second, empty repository over a transient Garage error.
#
# Data: a dataset of our own on zippy (the SSD pool), prevent_destroy, as a
# bind mount, so removing the app never removes it (as garage.tf). The
# backups themselves are in Garage, not here: it holds Kopia's config, cache
# and logs. (truenas_dataset.kopia_traefik, Traefik's ACME storage, is the
# ingress app's now; see nas_ingress.tf.)
#
# Secrets: the repository password and the UI and control passwords are
# generated here and written to Doppler hosts-at-home/prd (KOPIA), and passed
# to the container as environment. They are in the compose, so also in this
# stack's state (encrypted; CI can read it, see README.md "In CI").
#
# Updating the compose is an in-place update; never rename the app (app_name
# forces a replace), as garage.tf.

locals {
  # renovate: datasource=docker
  kopia_image = "kopia/kopia:0.23.1@sha256:89fd95ee2942880ca00eae964266958a394421ddbdf69bca62e38afc55f5900e"

  kopia_hostname = "kopia.nas.rtrox.io"
  kopia_bucket   = "kopia-v2"
  # The retired first repository (see the header); its bucket stays until it's
  # cleaned out.
  kopia_bucket_v1 = "kopia"
  kopia_region    = "garage"
  # The server reaches Garage over Docker networking (it joins garage.tf's
  # compose network), never over the LAN: Kopia takes host:port plus
  # --disable-tls, not a URL, and the traffic stays on the NAS's bridge.
  kopia_garage_host = "garage:3900"
  # The endpoint for the laptop (README.md: creating the repository, recovery
  # straight from Garage): HTTPS through the ingress app, a URL here, a bare
  # host (no port, no --disable-tls) in Kopia's flags.
  kopia_s3_endpoint = "https://${local.nas_ingress_garage_s3_hostname}"

  # Kopia's server port: HTTPS and gRPC, self-signed. Not published; the
  # ingress app reaches it over this app's compose network.
  kopia_server_port = 51515

  # The identity the server connects as. It's the repository's maintenance
  # owner (the repository is created as this user@host, README.md): only one
  # user@host may run maintenance, and it should be the always-on server, not
  # a desktop.
  kopia_server_identity = { username = "kopia", hostname = "nas" }

  # The UI's basic-auth user (KOPIA_SERVER_USERNAME). Not a secret.
  kopia_ui_username = "admin"

  # Kopia's Prometheus metrics (see kopia_start); the cluster scrapes
  # kopia.nas.rtrox.io on this port.
  kopia_metrics_port = 51516

  # Connect if not connected to this endpoint and bucket, then serve. `repository status`
  # fails when there's no config yet (or it can't open the repository); the
  # greps fail while the config on the dataset still names an older endpoint
  # or bucket (it stores the ones it was connected with, and `status` alone
  # would keep using them). Then `connect` (which overwrites the existing config) opens the
  # existing repository or fails, and the container restarts. Never
  # `repository create`. Once connected to the current endpoint, later starts
  # only reconnect when the config or status check fails. No `$` anywhere: Compose would interpolate it,
  # and every secret reaches kopia through its own environment variables
  # (KOPIA_PASSWORD, AWS_*, KOPIA_SERVER_*).
  kopia_start = join("\n", [
    "set -e",
    join(" ", [
      "grep -q '\"endpoint\": *\"${local.kopia_garage_host}\"' /data/config/repository.config 2>/dev/null &&",
      "grep -q '\"bucket\": *\"${local.kopia_bucket}\"' /data/config/repository.config 2>/dev/null &&",
      "kopia repository status >/dev/null 2>&1 ||",
      "kopia repository connect s3",
      "--bucket=${local.kopia_bucket}",
      "--endpoint=${local.kopia_garage_host}",
      "--disable-tls",
      "--region=${local.kopia_region}",
      "--override-username=${local.kopia_server_identity.username}",
      "--override-hostname=${local.kopia_server_identity.hostname}",
    ]),
    join(" ", [
      "exec kopia server start",
      "--address=0.0.0.0:${local.kopia_server_port}",
      # Prometheus metrics (server internals: uploads, cache, errors, Go
      # runtime), plain HTTP and unauthenticated, published on app_address
      # for the cluster's Prometheus (ScrapeConfig `kopia`). Nothing secret.
      "--metrics-listen-addr=0.0.0.0:${local.kopia_metrics_port}",
      # Kopia's gRPC needs TLS (`--insecure` doesn't work for clients): a
      # self-signed certificate generated in memory at each start. Only
      # the ingress app's Traefik sees it, over this app's compose network
      # (nas_ingress.tf, its serversTransport).
      "--tls-generate-cert",
    ]),
  ])

  kopia_compose = {
    services = {
      kopia = {
        image      = local.kopia_image
        entrypoint = ["/bin/sh", "-c"]
        command    = [local.kopia_start]
        # The apps user, which the APPS dataset preset gives access to.
        user     = "568:568"
        hostname = local.kopia_server_identity.hostname
        restart  = "unless-stopped"
        environment = {
          # Everything on the one dataset, so kopia creates the directories
          # itself as 568 (the image's defaults are under /app, owned by root).
          KOPIA_CONFIG_PATH     = "/data/config/repository.config"
          KOPIA_CACHE_DIRECTORY = "/data/cache"
          KOPIA_LOG_DIR         = "/data/logs"
          HOME                  = "/data/home"

          # Never write the repository password to disk: connect defaults to
          # saving it next to the config (repository.config.kopia-password).
          # The server reads it from KOPIA_PASSWORD at every start anyway.
          KOPIA_PERSIST_CREDENTIALS_ON_CONNECT = "false"
          KOPIA_PASSWORD                       = sensitive(random_password.kopia_repository_v2.result)
          AWS_ACCESS_KEY_ID                    = sensitive(module.garage_kopia_v2.keys[local.kopia_bucket].application_key_id)
          AWS_SECRET_ACCESS_KEY                = sensitive(module.garage_kopia_v2.keys[local.kopia_bucket].application_key)

          KOPIA_SERVER_USERNAME         = local.kopia_ui_username
          KOPIA_SERVER_PASSWORD         = sensitive(random_password.kopia_server.result)
          KOPIA_SERVER_CONTROL_PASSWORD = sensitive(random_password.kopia_server_control.result)
        }
        ports = [
          "${local.nas_app_address}:${local.kopia_metrics_port}:${local.kopia_metrics_port}",
        ]
        # The app's own network (the ingress app reaches kopia:51515 on it)
        # and Garage's, for garage:3900.
        networks = ["default", "garage"]
        volumes = [
          "${truenas_dataset.kopia.mount_point}:/data",
        ]
      }
    }
    networks = {
      garage = {
        name     = local.nas_ingress_backend_networks.garage
        external = true
      }
    }
  }
}

# Kopia's config, cache and logs. Small records would suit the config, but
# the cache holds pack blobs (up to ~20 MB), so the default 128K stays.
resource "truenas_dataset" "kopia" {
  pool       = "zippy"
  name       = "kopia"
  share_type = "APPS"

  lifecycle {
    prevent_destroy = true
  }
}

# The retired v1 repository's bucket and key, unused; kept until it's cleaned
# out.
module "garage_kopia" {
  source = "../../modules/garage-store"

  endpoint = local.kopia_s3_endpoint
  name     = local.kopia_bucket_v1
  keys     = { (local.kopia_bucket_v1) = {} }

  depends_on = [truenas_app.garage]
}

# The repository's bucket and its key (read and write on it only).
module "garage_kopia_v2" {
  source = "../../modules/garage-store"

  endpoint = local.kopia_s3_endpoint
  name     = local.kopia_bucket
  keys     = { (local.kopia_bucket) = {} }

  depends_on = [truenas_app.garage]
}

# The repository password encrypts every backup. **Losing it loses every
# backup**; the owner keeps a Bitwarden copy. prevent_destroy refuses a
# `-replace`: a new value wouldn't open the existing repository. Changing it
# means a new repository (README.md, "Kopia"). No symbols in any of
# these: Compose would treat a `$` as interpolation.
resource "random_password" "kopia_repository_v2" {
  length  = 48
  special = false

  lifecycle {
    prevent_destroy = true
  }
}

# The retired v1 repository's password, kept (in Doppler as
# repository_password_v1) until that repository is cleaned out.
resource "random_password" "kopia_repository" {
  length  = 48
  special = false

  lifecycle {
    prevent_destroy = true
  }
}

# The web UI's basic-auth password (user kopia_ui_username).
resource "random_password" "kopia_server" {
  length  = 32
  special = false
}

# The control API's password (user server-control, Kopia's default).
resource "random_password" "kopia_server_control" {
  length  = 32
  special = false
}

resource "truenas_app" "kopia" {
  app_name       = "kopia"
  custom_compose = yamlencode(local.kopia_compose)

  lifecycle {
    precondition {
      condition = (
        can(cidrhost("${local.nas_app_address}/32", 0)) &&
        !strcontains(coalesce(local.nas_app_address, ":"), ":")
      )
      error_message = "nas.rtrox.io has no valid IPv4 app_address in inventory/hosts.yaml."
    }
  }

  # compose up fails if ix-garage_default doesn't exist (README.md, "NAS
  # ingress"): truenas_app.garage must be applied first.
  depends_on = [
    truenas_dataset.kopia,
    module.garage_kopia_v2,
    truenas_app.garage,
  ]
}


# {repository_password, repository_password_v1, server_username,
# server_password, server_control_password}. The repository password is the one
# to keep safe; repository_password_v1 opens the retired v1 repository.
resource "doppler_secret" "kopia" {
  provider = doppler.hosts_at_home_prd

  project = "hosts-at-home"
  config  = "prd"
  name    = "KOPIA"
  value = jsonencode({
    repository_password     = random_password.kopia_repository_v2.result
    repository_password_v1  = random_password.kopia_repository.result
    server_username         = local.kopia_ui_username
    server_password         = random_password.kopia_server.result
    server_control_password = random_password.kopia_server_control.result
  })
}

# {application_key_id, application_key, endpoint, bucket, region}, the shape of
# clusters/mini's *_LOCAL_BUCKET keys. The endpoint is the HTTPS one through
# the ingress app, for the laptop; the server itself uses garage:3900 (above).
resource "doppler_secret" "kopia_local_bucket" {
  provider = doppler.hosts_at_home_prd

  lifecycle {
    # The provider only knows a key's secret from its create (or an import
    # with the secret): never write an empty key over a live secret.
    precondition {
      condition = (
        try(length(module.garage_kopia_v2.keys[local.kopia_bucket].application_key_id), 0) > 0 &&
        try(length(module.garage_kopia_v2.keys[local.kopia_bucket].application_key), 0) > 0
      )
      error_message = "The Garage key for KOPIA_LOCAL_BUCKET has no ID or secret in state; don't write it to Doppler."
    }
  }

  project = "hosts-at-home"
  config  = "prd"
  name    = "KOPIA_LOCAL_BUCKET"
  value = jsonencode({
    application_key_id = module.garage_kopia_v2.keys[local.kopia_bucket].application_key_id
    application_key    = module.garage_kopia_v2.keys[local.kopia_bucket].application_key
    endpoint           = module.garage_kopia_v2.bucket.endpoint
    bucket             = module.garage_kopia_v2.bucket.name
    region             = local.kopia_region
  })
}
