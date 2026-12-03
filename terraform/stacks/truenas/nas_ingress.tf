# NAS ingress: a TrueNAS custom app on the main NAS running Traefik, which
# terminates TLS for the NAS's apps (issue #2404, phase 1). One HTTPS
# entrypoint on the NAS's apps address (inventory `app_address`, an interface
# alias; the TrueNAS UI is bound to `address` only, so the two never share an
# address), port 443, with Let's Encrypt certificates by DNS-01 (Cloudflare):
#
#   kopia.nas.rtrox.io         -> kopia:51515 (Kopia's server, HTTPS and gRPC)
#   s3.nas.rtrox.io            -> garage:3900 (Garage's S3 API, path-style)
#   garage-admin.nas.rtrox.io  -> garage:3903 (Garage's admin API, /metrics)
#
# Docker networking, not host networking: Traefik runs as 568 and listens on
# 8443 inside the container (binding 443 would need root, since Docker gives
# a non-root user no capabilities and the image's binary has none), published
# as app_address:443. It reaches the backends by service name by joining the
# other apps' default compose networks as external networks (names below).
# No backend port is published for it: Kopia's 51515 isn't published at all,
# and neither are Garage's 3900 and 3903 (#2404 phase 3).
#
# **Boot order:** `compose up` fails if an external network doesn't exist, so
# this app can only be deployed while kopia and garage exist. depends_on below
# orders the apply; redeploying this app while either is stopped takes all
# three names down. See README.md ("NAS ingress (Traefik)") for the fix.
#
# Traefik, not Caddy: Caddy's official image has no Cloudflare DNS module.
# Its own dashboard and API stay off (no --api flags).
#
# Data: truenas_dataset.kopia_traefik (prevent_destroy, a bind mount) holds
# acme.json, so the certificate Kopia's old in-app Traefik obtained carries
# over. Its address and name are kept from that time; never rename either
# (a name change is a replace, which prevent_destroy refuses).
#
# Secrets: the DNS-01 token comes from foundation (kopia_acme_token.tf)
# through the sensitive variable kopia_acme_cloudflare_token (Zone Read and
# DNS Write on rtrox.io). It's in the compose, so also in this stack's state
# (encrypted; CI can read it, see README.md "In CI"). Its Kopia-specific name
# is historical; a generic name is a later foundation change.
#
# Updating the compose is an in-place update; never rename the app (app_name
# forces a replace), as garage.tf. No `$` anywhere in the compose: Compose
# would interpolate it.

locals {
  # renovate: datasource=docker
  nas_ingress_traefik_image = "traefik:v3.8.0@sha256:00c9734983e74ae35a1fc18eaee9e9da13f3dde95c4e45b3b8c3b60e0dbd2d17"

  nas_ingress_garage_s3_hostname    = "s3.nas.rtrox.io"
  nas_ingress_garage_admin_hostname = "garage-admin.nas.rtrox.io"

  # The backend apps' default compose networks (TrueNAS names a custom app's
  # compose project ix-<app_name>), joined as external networks. Checked on
  # the NAS with `docker network ls` on 2026-12-02.
  nas_ingress_backend_networks = {
    kopia  = "ix-kopia_default"
    garage = "ix-garage_default"
  }

  nas_ingress_dynamic = yamlencode({
    http = {
      routers = {
        kopia = {
          rule        = "Host(`${local.kopia_hostname}`)"
          entryPoints = ["websecure"]
          service     = "kopia"
          tls         = { certResolver = "letsencrypt" }
        }
        # Path-style only: Garage has no root_domain, so no vhost buckets
        # and no wildcard name or certificate.
        garage-s3 = {
          rule        = "Host(`${local.nas_ingress_garage_s3_hostname}`)"
          entryPoints = ["websecure"]
          service     = "garage-s3"
          tls         = { certResolver = "letsencrypt" }
        }
        garage-admin = {
          rule        = "Host(`${local.nas_ingress_garage_admin_hostname}`)"
          entryPoints = ["websecure"]
          service     = "garage-admin"
          tls         = { certResolver = "letsencrypt" }
        }
      }
      services = {
        kopia = {
          loadBalancer = {
            # An https backend: Traefik negotiates HTTP/2 (ALPN), which gRPC
            # needs, and passes the UI's HTTP/1.1 through the same way.
            servers          = [{ url = "https://kopia:${local.kopia_server_port}" }]
            serversTransport = "kopia"
          }
        }
        # The Host header passes through unchanged (Traefik's default), which
        # S3 signatures (SigV4 signs it) need.
        garage-s3 = {
          loadBalancer = {
            servers = [{ url = "http://garage:3900" }]
          }
        }
        garage-admin = {
          loadBalancer = {
            servers = [{ url = "http://garage:3903" }]
          }
        }
      }
      serversTransports = {
        # Kopia's certificate is self-signed and regenerated at every start,
        # so it can't be verified. Acceptable only because this hop stays on
        # the host, over the kopia app's compose network (51515 isn't
        # published); clients verify Traefik's public certificate.
        kopia = { insecureSkipVerify = true }
      }
    }
  })

  nas_ingress_compose = {
    services = {
      traefik = {
        image = local.nas_ingress_traefik_image
        # Non-root, so it listens on 8443 inside the container; the host side
        # is app_address:443.
        user    = "568:568"
        restart = "unless-stopped"
        command = [
          "traefik",
          "--global.checkNewVersion=false",
          "--global.sendAnonymousUsage=false",
          "--log.level=INFO",
          "--entryPoints.websecure.address=:8443",
          # Kopia's sessions are long gRPC streams; v3's default 60s read
          # timeout would cut uploads mid-snapshot (large S3 uploads too).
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
          "${local.nas_app_address}:443:8443",
        ]
        volumes = [
          "${truenas_dataset.kopia_traefik.mount_point}:/data",
        ]
        configs = [
          { source = "traefik_dynamic", target = "/etc/traefik/dynamic.yaml" },
        ]
        networks = keys(local.nas_ingress_backend_networks)
      }
    }
    networks = {
      for k, name in local.nas_ingress_backend_networks : k => {
        name     = name
        external = true
      }
    }
    configs = {
      traefik_dynamic = { content = local.nas_ingress_dynamic }
    }
  }
}

# Traefik's ACME account and certificates (acme.json): kept so a restart
# doesn't re-issue against Let's Encrypt's rate limits. Made for Kopia's
# in-app Traefik, hence the name; the ingress app uses it now, so Kopia's
# certificate carried over.
resource "truenas_dataset" "kopia_traefik" {
  pool       = "zippy"
  name       = "kopia-traefik"
  share_type = "APPS"

  lifecycle {
    prevent_destroy = true
  }
}

resource "truenas_app" "nas_ingress" {
  app_name       = "nas-ingress"
  custom_compose = yamlencode(local.nas_ingress_compose)

  # Provider 3.1.0+ enforces timeouts (20 minutes by default); a slow image
  # pull on a deploy or update shouldn't fail the apply.
  timeouts {
    create = "30m"
    update = "30m"
  }

  lifecycle {
    precondition {
      condition = (
        can(cidrhost("${local.nas_app_address}/32", 0)) &&
        !strcontains(coalesce(local.nas_app_address, ":"), ":")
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

  # The kopia app's update frees app_address:443 (its old Traefik) and both
  # apps' compose networks must exist before this app starts.
  depends_on = [
    truenas_dataset.kopia_traefik,
    truenas_app.kopia,
    truenas_app.garage,
  ]
}

# garage-admin.nas.rtrox.io -> the NAS's apps address, DNS-only, from
# inventory (records.tf). s3.nas.rtrox.io is garage.tf's record.
resource "cloudflare_dns_record" "garage_admin" {
  zone_id = local.zone_id
  name    = local.nas_ingress_garage_admin_hostname
  type    = "A"
  content = local.nas_app_address
  comment = "Garage admin API on the NAS (Traefik)"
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
