# The existing notification integrations, looked up by kind (both have empty
# names; the lookup takes the first of each kind, and the account has exactly
# one discord and one email integration today). An unmatched kind returns an
# empty id, and empty channel ids are silently dropped by the provider, so the
# postconditions fail the plan instead of creating a check without its alerts.
data "healthchecksio_channel" "discord" {
  kind = "discord"

  lifecycle {
    postcondition {
      condition     = self.id != ""
      error_message = "No discord integration found in healthchecks.io."
    }
  }
}

data "healthchecksio_channel" "email" {
  kind = "email"

  lifecycle {
    postcondition {
      condition     = self.id != ""
      error_message = "No email integration found in healthchecks.io."
    }
  }
}

locals {
  channels = [
    data.healthchecksio_channel.discord.id,
    data.healthchecksio_channel.email.id,
  ]
}
