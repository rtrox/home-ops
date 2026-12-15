# The existing notification integrations, looked up by kind (both have empty
# names). Every check gets both, as the hand-made ones do. If a kind isn't
# found the data source returns an empty id, which fails the checks' channel
# validation (must be a UUID) at plan time, so a check is never made without
# its alerts.
data "healthchecksio_channel" "discord" {
  kind = "discord"
}

data "healthchecksio_channel" "email" {
  kind = "email"
}

locals {
  channels = [
    data.healthchecksio_channel.discord.id,
    data.healthchecksio_channel.email.id,
  ]
}
