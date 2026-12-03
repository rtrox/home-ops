# Kopia repository server (trial), a TrueNAS custom app on the main NAS next
# to Garage: the central server desktop backups connect to, replacing
# Duplicacy. Off-site copy: kopia_offsite.tf; monitoring is a metrics scrape and a
# blackbox probe (README.md, "Monitoring").
#
# Two containers on the app's own compose network:
#   kopia    `kopia server start` on :51515 (HTTPS and gRPC), not published on
#            the host: only Traefik reaches it. Its Prometheus metrics
#            (:51516, plain HTTP) are published on the apps address.
#   traefik  HTTPS on the NAS's apps address (inventory `app_address`, an
#            interface alias; the TrueNAS UI is bound to `address` only, so
#            the two never share an address), port 443, with a Let's Encrypt
#            certificate for kopia.nas.rtrox.io by DNS-01 (Cloudflare).
#            Clients connect to https://kopia.nas.rtrox.io and need no
#            certificate fingerprint.
#
# Traefik, not Caddy: Caddy's official image has no Cloudflare DNS module.
# Kopia's docs only show nginx in front (`grpc_pass grpcs://`); Traefik to
# Kopia over gRPC is untested here, the first thing to prove after the apply.
#
# The repository is Garage bucket `kopia` (its key below, KOPIA_LOCAL_BUCKET).
# The container only ever CONNECTS to it, never creates it: the owner creates
# it once by hand (README.md). Creating on a failed connect could start a
# second, empty repository over a transient Garage error.
#
# Data: two datasets of our own on zippy (the SSD pool), both prevent_destroy,
# as bind mounts, so removing the app never removes them (as garage.tf). The
# backups themselves are in Garage, not here: these hold Kopia's config, cache
# and logs, and Traefik's ACME account and certificate.
#
# Secrets: the repository password and the UI and control passwords are
# generated here and written to Doppler hosts-at-home/prd (KOPIA), and passed
# to the container as environment; the DNS-01 token comes from foundation
# (kopia_acme_token.tf) through the sensitive variable
# kopia_acme_cloudflare_token. All are in the compose, so also in this stack's
# state (encrypted; CI can read it, see README.md "In CI").
#
# Updating the compose is an in-place update; never rename the app (app_name
# forces a replace), as garage.tf.

locals {
  # renovate: datasource=docker
  kopia_image = "kopia/kopia:0.23.1@sha256:89fd95ee2942880ca00eae964266958a394421ddbdf69bca62e38afc55f5900e"
  # renovate: datasource=docker
  kopia_traefik_image = "traefik:v3.8.0@sha256:00c9734983e74ae35a1fc18eaee9e9da13f3dde95c4e45b3b8c3b60e0dbd2d17"

  kopia_hostname = "kopia.nas.rtrox.io"
  kopia_bucket   = "kopia"
  kopia_region   = "garage"
  # Kopia takes host:port plus --disable-tls, not a URL; Garage is plain HTTP.
  kopia_s3_host     = "s3.nas.rtrox.io:3900"
  kopia_s3_endpoint = "http://${local.kopia_s3_host}"

  # The NAS's apps address (inventory app_address), where Traefik publishes
  # 443 and kopia.nas.rtrox.io points.
  kopia_app_address = try(local.inventory_all_hosts["nas.rtrox.io"].app_address, null)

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

  # Connect if not connected, then serve. `repository status` fails when
  # there's no config yet (or it can't open the repository); `connect` then
  # opens the existing repository or fails, and the container restarts. Never
  # `repository create`. No `$` anywhere: Compose would interpolate it, and
  # every secret reaches kopia through its own environment variables
  # (KOPIA_PASSWORD, AWS_*, KOPIA_SERVER_*).
  kopia_start = join("\n", [
    "set -e",
    join(" ", [
      "kopia repository status >/dev/null 2>&1 ||",
      "kopia repository connect s3",
      "--bucket=${local.kopia_bucket}",
      "--endpoint=${local.kopia_s3_host}",
      "--disable-tls",
      "--region=${local.kopia_region}",
      "--override-username=${local.kopia_server_identity.username}",
      "--override-hostname=${local.kopia_server_identity.hostname}",
    ]),
    join(" ", [
      "exec kopia server start",
      "--address=0.0.0.0:51515",
      # Prometheus metrics (server internals: uploads, cache, errors, Go
      # runtime), plain HTTP and unauthenticated, published on app_address
      # for the cluster's Prometheus (ScrapeConfig `kopia`). Nothing secret.
      "--metrics-listen-addr=0.0.0.0:${local.kopia_metrics_port}",
      # Kopia's gRPC needs TLS (`--insecure` doesn't work for clients): a
      # self-signed certificate generated in memory at each start. Only
      # Traefik sees it, over the compose network (see the serversTransport).
      "--tls-generate-cert",
    ]),
  ])

  kopia_traefik_dynamic = yamlencode({
    http = {
      routers = {
        kopia = {
          rule        = "Host(`${local.kopia_hostname}`)"
          entryPoints = ["websecure"]
          service     = "kopia"
          tls         = { certResolver = "letsencrypt" }
        }
      }
      services = {
        kopia = {
          loadBalancer = {
            # An https backend: Traefik negotiates HTTP/2 (ALPN), which gRPC
            # needs, and passes the UI's HTTP/1.1 through the same way.
            servers          = [{ url = "https://kopia:51515" }]
            serversTransport = "kopia"
          }
        }
      }
      serversTransports = {
        # Kopia's certificate is self-signed and regenerated at every start,
        # so it can't be verified. Acceptable only because this hop never
        # leaves the app's compose network (51515 isn't published); clients
        # verify Traefik's public certificate.
        kopia = { insecureSkipVerify = true }
      }
    }
  })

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

          KOPIA_PASSWORD        = sensitive(random_password.kopia_repository.result)
          AWS_ACCESS_KEY_ID     = sensitive(module.garage_kopia.keys[local.kopia_bucket].application_key_id)
          AWS_SECRET_ACCESS_KEY = sensitive(module.garage_kopia.keys[local.kopia_bucket].application_key)

          KOPIA_SERVER_USERNAME         = local.kopia_ui_username
          KOPIA_SERVER_PASSWORD         = sensitive(random_password.kopia_server.result)
          KOPIA_SERVER_CONTROL_PASSWORD = sensitive(random_password.kopia_server_control.result)
        }
        ports = [
          "${local.kopia_app_address}:${local.kopia_metrics_port}:${local.kopia_metrics_port}",
        ]
        volumes = [
          "${truenas_dataset.kopia.mount_point}:/data",
        ]
      }

      traefik = {
        image = local.kopia_traefik_image
        # Non-root, so it listens on 8443 inside the container (binding 443
        # needs NET_BIND_SERVICE); the host side is app_address:443.
        user    = "568:568"
        restart = "unless-stopped"
        command = [
          "traefik",
          "--global.checkNewVersion=false",
          "--global.sendAnonymousUsage=false",
          "--log.level=INFO",
          "--entryPoints.websecure.address=:8443",
          # Kopia's sessions are long gRPC streams; v3's default 60s read
          # timeout would cut uploads mid-snapshot.
          "--entryPoints.websecure.transport.respondingTimeouts.readTimeout=0s",
          "--entryPoints.websecure.transport.respondingTimeouts.writeTimeout=0s",
          "--providers.file.filename=/etc/traefik/dynamic.yaml",
          # No ACME email: Let's Encrypt no longer sends expiry mail, and an
          # address here would be personal data in the repo.
          "--certificatesResolvers.letsencrypt.acme.storage=/data/acme.json",
          "--certificatesResolvers.letsencrypt.acme.dnsChallenge.provider=cloudflare",
          # Check propagation against public resolvers, not the LAN's
          # (internal DNS may answer for rtrox.io itself).
          "--certificatesResolvers.letsencrypt.acme.dnsChallenge.resolvers=1.1.1.1:53,1.0.0.1:53",
        ]
        environment = {
          CF_DNS_API_TOKEN = var.kopia_acme_cloudflare_token
        }
        ports = [
          "${local.kopia_app_address}:443:8443",
        ]
        volumes = [
          "${truenas_dataset.kopia_traefik.mount_point}:/data",
        ]
        configs = [
          { source = "traefik_dynamic", target = "/etc/traefik/dynamic.yaml" },
        ]
        depends_on = ["kopia"]
      }
    }
    configs = {
      traefik_dynamic = { content = local.kopia_traefik_dynamic }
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

# Traefik's ACME account and certificate (acme.json): kept so a restart
# doesn't re-issue against Let's Encrypt's rate limits.
resource "truenas_dataset" "kopia_traefik" {
  pool       = "zippy"
  name       = "kopia-traefik"
  share_type = "APPS"

  lifecycle {
    prevent_destroy = true
  }
}

# The repository's bucket and its key (read and write on it only), like
# duplicacy.tf.
module "garage_kopia" {
  source = "../../modules/garage-store"

  endpoint = local.kopia_s3_endpoint
  name     = local.kopia_bucket
  keys     = { (local.kopia_bucket) = {} }

  depends_on = [truenas_app.garage]
}

# The repository password encrypts every backup. **Losing it loses every
# backup**; the owner keeps a Bitwarden copy. prevent_destroy refuses a
# `-replace`: a new value wouldn't open the existing repository. Changing it
# isn't supported (README.md, "Kopia (trial)"). No symbols in any of
# these: Compose would treat a `$` as interpolation.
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
        can(cidrhost("${local.kopia_app_address}/32", 0)) &&
        !strcontains(coalesce(local.kopia_app_address, ":"), ":")
      )
      error_message = "nas.rtrox.io has no valid IPv4 app_address in inventory/hosts.yaml."
    }
    # A precondition, not a validation: the variable is generated
    # (_providers.tf). An empty token would start Traefik without DNS-01.
    precondition {
      # nonsensitive on the boolean only, never the token.
      condition     = nonsensitive(length(trimspace(var.kopia_acme_cloudflare_token)) > 0)
      error_message = "kopia_acme_cloudflare_token is empty: apply foundation first (CLOUDFLARE_KOPIA_ACME_TOKEN in tf-at-home)."
    }
  }

  depends_on = [
    truenas_dataset.kopia,
    truenas_dataset.kopia_traefik,
    module.garage_kopia,
  ]
}

# kopia.nas.rtrox.io -> the NAS's apps address (not its UI address), DNS-only.
# From inventory, so the NAS's move is an inventory edit (records.tf).
resource "cloudflare_dns_record" "kopia" {
  zone_id = local.zone_id
  name    = local.kopia_hostname
  type    = "A"
  content = local.kopia_app_address
  comment = "Kopia repository server on the NAS (Traefik)"
  proxied = false
  ttl     = 1

  lifecycle {
    precondition {
      condition = (
        can(cidrhost("${local.kopia_app_address}/32", 0)) &&
        !strcontains(coalesce(local.kopia_app_address, ":"), ":")
      )
      error_message = "nas.rtrox.io has no valid IPv4 app_address in inventory/hosts.yaml."
    }
  }
}

# {repository_password, server_username, server_password,
# server_control_password}. The repository password is the one to keep safe.
resource "doppler_secret" "kopia" {
  provider = doppler.hosts_at_home_prd

  project = "hosts-at-home"
  config  = "prd"
  name    = "KOPIA"
  value = jsonencode({
    repository_password     = random_password.kopia_repository.result
    server_username         = local.kopia_ui_username
    server_password         = random_password.kopia_server.result
    server_control_password = random_password.kopia_server_control.result
  })
}

# {application_key_id, application_key, endpoint, bucket, region}, the shape of
# DUPLICACY_LOCAL_BUCKET (duplicacy.tf). Kopia takes the endpoint as host:port
# with --disable-tls (README.md).
resource "doppler_secret" "kopia_local_bucket" {
  provider = doppler.hosts_at_home_prd

  lifecycle {
    # The provider only knows a key's secret from its create (or an import
    # with the secret): never write an empty key over a live secret.
    precondition {
      condition = (
        try(length(module.garage_kopia.keys[local.kopia_bucket].application_key_id), 0) > 0 &&
        try(length(module.garage_kopia.keys[local.kopia_bucket].application_key), 0) > 0
      )
      error_message = "The Garage key for KOPIA_LOCAL_BUCKET has no ID or secret in state; don't write it to Doppler."
    }
  }

  project = "hosts-at-home"
  config  = "prd"
  name    = "KOPIA_LOCAL_BUCKET"
  value = jsonencode({
    application_key_id = module.garage_kopia.keys[local.kopia_bucket].application_key_id
    application_key    = module.garage_kopia.keys[local.kopia_bucket].application_key
    endpoint           = module.garage_kopia.bucket.endpoint
    bucket             = module.garage_kopia.bucket.name
    region             = local.kopia_region
  })
}
