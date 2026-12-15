# The ZTNet droplet (DigitalOcean), imported unchanged (#2555, step 6). Only
# the droplet itself: the default sfo3 VPC and the `docker` tag stay unmanaged
# (the tag is a plain string here). Its DNS record stays in the `dns` stack
# until a later PR moves it.
import {
  to = digitalocean_droplet.ztnet
  id = "594374490"
}

resource "digitalocean_droplet" "ztnet" {
  name   = "ztnet.rtrox.io"
  region = "sfo3"
  size   = "s-1vcpu-512mb-10gb"
  # A base image with no slug (id 234194767, Debian 13); the API doesn't return
  # the creation-time image reliably, so it is ignored below.
  image = "debian-13-x64"

  droplet_agent = true
  backups       = false
  monitoring    = false
  ipv6          = false
  tags          = ["docker"]

  lifecycle {
    # image, ssh_keys, user_data and droplet_agent are creation-time inputs the
    # API doesn't return (droplet_agent reads back null on import), and a change
    # to any of them REPLACES the droplet: the import would plan a destroy and
    # create otherwise (seen for droplet_agent in the first plan, Dec 14).
    ignore_changes = [image, ssh_keys, user_data, droplet_agent]
    # The droplet holds ZTNet's controller state: never destroy it by plan.
    prevent_destroy = true
  }
}
