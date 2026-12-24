# The account, found through one of its zones (as the proxmox stack finds
# rtrox.io). CI's read-only token has Zone Read but no account permission: the
# one that lists accounts (Account Settings Read) also reads account members
# and audit logs, so it isn't granted. All the zones are in this account.
data "cloudflare_zone" "rtrox_io" {
  filter = {
    name = "rtrox.io"
  }
}

locals {
  account_id = data.cloudflare_zone.rtrox_io.account.id

  # Every zone gets these, last. The bot rule (bots and high threat scores) is
  # left off zones with short_links = true.
  waf_bot_rules = [
    {
      description = "Firewall rule to block bots and threats determined by CF"
      expression  = "(cf.client.bot) or (cf.threat_score gt 14)"
      action      = "block"
    },
  ]
  waf_country_rules = [
    {
      description = "Firewall rule to block certain countries"
      expression  = "(ip.geoip.country in {\"CN\" \"IN\" \"KP\" \"RU\"})"
      action      = "block"
    },
  ]

  # The short domains only: block paths that can't be a short link, before they
  # reach curt's Worker and use up its daily requests (scanners asking for
  # /.env, /wp-login.php, /cgi-bin/x). curt's slugs are letters, digits, - and _
  # (packages/shared/src/slug.ts there), so a path with a dot or a second
  # segment never is one. Left alone: a trailing slash or + (the preview page),
  # and the paths curt or Cloudflare answers. Only the short host itself, so
  # app.trx.fm (curt's admin, with its API) isn't touched.
  waf_short_link_rules = {
    for name, z in local.zones : name => [
      {
        description = "Block paths that can't be a short link"
        expression = join(" and ", [
          "(http.host eq \"${name}\")",
          "(http.request.uri.path contains \".\" or (http.request.uri.path wildcard \"/*/*\" and not ends_with(http.request.uri.path, \"/\")) or http.request.uri.path wildcard \"/*/*/\")",
          "not (lower(http.request.uri.path) in {\"/robots.txt\" \"/favicon.ico\"})",
          "not starts_with(lower(http.request.uri.path), \"/.well-known/\")",
          "not starts_with(http.request.uri.path, \"/cdn-cgi/\")",
        ])
        action = "block"
      },
    ] if try(z.short_links, false)
  }

  # Zone -> its own WAF rules, which come before the defaults, whether DNSSEC is
  # managed (and on) for it, and optionally short_links (default false): curt's
  # short domains, which let bots through (link previews) and get a rate limit,
  # an HTTPS redirect (rate_limits.tf, zone_settings.tf) and the rule above.
  # dnssec_paused (default false) sets that zone's DNSSEC to disabled, keeping
  # the resource: used to restart a signing that stuck at "pending" (no DS at
  # the registry, e.g. enabled before a registrar transfer finished). Only
  # pause a zone with no DS record (`dig +short DS <zone>` is empty), or
  # resolution breaks; drop the flag a couple of hours later to re-enable.
  zones = {
    "missprissquilts.com" = { waf_rules = [], dnssec = true }
    "qol.ink"             = { waf_rules = [], dnssec = true }
    "rmt.dev"             = { waf_rules = [], dnssec = true, short_links = true }
    "rtrox.co"            = { waf_rules = [], dnssec = true }
    "rtrox.com"           = { waf_rules = [], dnssec = true }
    "rtrox.dev"           = { waf_rules = [], dnssec = true }
    "rtrox.io" = {
      # Unsigned on purpose: split DNS (an internal Knot zone overrides it).
      dnssec = false
      waf_rules = [
        {
          description  = "Skip bot/threat blocking for Flux GitHub webhook receivers"
          expression   = "(http.host contains \"flux-\") and (http.request.uri.path contains \"/hook/\")"
          action       = "skip"
          skip_ruleset = "current"
        },
      ]
    }
    "rvl.ink"   = { waf_rules = [], dnssec = true }
    "sxl.ink"   = { waf_rules = [], dnssec = true }
    "troxel.io" = { waf_rules = [], dnssec = true }
    "trx.fm"    = { waf_rules = [], dnssec = true, short_links = true }
    "trxl.ink"  = { waf_rules = [], dnssec = true, short_links = true }
    "trxl.io"   = { waf_rules = [], dnssec = true }
    "trxl.tech" = { waf_rules = [], dnssec = true }
  }
}

# curt's short domains (short_links = true).
locals {
  short_link_zones = toset([for name, z in local.zones : name if try(z.short_links, false)])
}

module "zone" {
  source   = "../../modules/cloudflare-zone"
  for_each = local.zones

  account_id = local.account_id
  domain     = each.key
  waf_custom_rules = concat(
    each.value.waf_rules,
    [for r in local.waf_bot_rules : r if !try(each.value.short_links, false)],
    lookup(local.waf_short_link_rules, each.key, []),
    local.waf_country_rules,
  )
}

# DNSSEC for every zone except rtrox.io. Destroying this resource disables
# DNSSEC (the provider sets status disabled, then deletes the settings), which
# can break resolution while the DS record is removed, hence prevent_destroy.
# The registrar (Cloudflare Registrar) publishes the DS record itself.
# To turn DNSSEC off for a zone, set status = "disabled" and apply (Cloudflare
# pulls the DS first); never just delete the entry. Until the registry has a
# new zone's DS, Cloudflare reports status "pending", so plans show
# pending -> active for it: harmless, and gone once the DS is published.
resource "cloudflare_zone_dnssec" "this" {
  for_each = { for name, z in local.zones : name => z if z.dnssec }

  zone_id = module.zone[each.key].zone_id
  status  = try(each.value.dnssec_paused, false) ? "disabled" : "active"

  lifecycle {
    prevent_destroy = true
  }
}
