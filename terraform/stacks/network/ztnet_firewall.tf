# DigitalOcean cloud firewall for the ZTNet droplet (owner decisions, Dec 14,
# 2026): SSH and the web UI stay public, SSH keys only (sshd refuses passwords;
# checked from outside on Dec 14, and it negotiates mlkem768x25519-sha256).
# Everything not listed here is dropped before it reaches the droplet.
#
# What answered publicly before this firewall (nmap, top 1000 TCP ports):
# 22 (sshd), 80 (Caddy, redirect to https) and 443 (Caddy, ZTNet login).
# ZeroTier's controller and peers need UDP 9993 from anywhere: members roam.
#
# A DigitalOcean firewall with no outbound rules blocks all outbound traffic,
# so the outbound rules below allow everything (the droplet talks to ZeroTier
# peers, Let's Encrypt, package mirrors and, later, B2 for the database dump).
locals {
  anywhere = ["0.0.0.0/0", "::/0"]
}

resource "digitalocean_firewall" "ztnet" {
  name        = "ztnet"
  droplet_ids = [digitalocean_droplet.ztnet.id]

  # SSH, public, keys only (see above).
  inbound_rule {
    protocol         = "tcp"
    port_range       = "22"
    source_addresses = local.anywhere
  }

  # Caddy: HTTP (redirect, and Let's Encrypt's HTTP-01) and HTTPS (ZTNet's UI
  # behind its login; TLS-ALPN-01).
  inbound_rule {
    protocol         = "tcp"
    port_range       = "80"
    source_addresses = local.anywhere
  }
  inbound_rule {
    protocol         = "tcp"
    port_range       = "443"
    source_addresses = local.anywhere
  }

  # ZeroTier (controller and peer traffic).
  inbound_rule {
    protocol         = "udp"
    port_range       = "9993"
    source_addresses = local.anywhere
  }

  # Ping and path-MTU discovery.
  inbound_rule {
    protocol         = "icmp"
    source_addresses = local.anywhere
  }

  outbound_rule {
    protocol              = "tcp"
    port_range            = "1-65535"
    destination_addresses = local.anywhere
  }
  outbound_rule {
    protocol              = "udp"
    port_range            = "1-65535"
    destination_addresses = local.anywhere
  }
  outbound_rule {
    protocol              = "icmp"
    destination_addresses = local.anywhere
  }
}
