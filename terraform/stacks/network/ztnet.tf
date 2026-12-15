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

  # DigitalOcean's own backups (in place, about 20% of the droplet's price), a
  # second layer under the nightly ZTNet backup job (#2555): a weekly whole-disk
  # image (the default policy; daily costs 30%), kept by DigitalOcean, not under
  # our Object Lock.
  backups    = true
  monitoring = false
  ipv6       = false
  tags       = ["docker"]
  # size: changing it resizes in place, but resize_disk (default true) grows the
  # disk permanently and graceful_shutdown (default false) hard-powers the droplet
  # off for it. Plan a resize deliberately.

  lifecycle {
    # image, ssh_keys, user_data and droplet_agent are creation-time inputs the
    # API doesn't return (droplet_agent reads back null on import), and a change
    # to any of them REPLACES the droplet: the import would plan a destroy and
    # create otherwise (seen for droplet_agent in the first plan, Dec 14).
    # droplet_agent isn't set here at all (the API never returns it, so it
    # couldn't be checked); it stays in the list so adding it later can't replace.
    # Turning monitoring or IPv6 on in the DO console would also force a replace:
    # prevent_destroy then fails every plan of this stack (PRs and drift) until
    # the config above matches.
    ignore_changes = [image, ssh_keys, user_data, droplet_agent]
    # The droplet holds ZTNet's controller state: never destroy it by plan.
    prevent_destroy = true
  }
}
