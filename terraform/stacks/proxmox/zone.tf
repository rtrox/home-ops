data "cloudflare_zone" "rtrox_io" {
  filter = {
    name = "rtrox.io"
  }
}
