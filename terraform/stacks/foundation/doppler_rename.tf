# The Doppler project tf-at-home was renamed to terraform by hand (phase 3,
# #2722): Doppler renames in place, but the provider can't, since `project`
# forces a replacement on everything under it. After the rename the provider
# finds nothing under the old name and drops those objects from the state, so
# the project, its environments and its managed root configs are imported here
# under the new name. The secrets are created again over themselves with the
# same values, and the service tokens on the project are minted again (the old
# ones keep working until they are revoked by hand).
#
# Delete this file after the apply.
import {
  to = doppler_project.this["terraform"]
  id = "terraform"
}

import {
  for_each = toset(["prd", "ci", "ci-apply", "export"])
  to       = doppler_environment.this["terraform/${each.key}"]
  id       = "terraform.${each.key}"
}

# export's root config is unmanaged (unmanaged_root, doppler.tf).
import {
  for_each = toset(["prd", "ci", "ci-apply"])
  to       = doppler_config.this["terraform/${each.key}"]
  id       = "terraform.${each.key}.${each.key}"
}
