# Adopt tags that already exist in NetBox (created by ansible/netbox/sync.yaml
# and import_macs.py). An import block needs NetBox's numeric id, which isn't
# known here, so the owner fills this map in before the first plan (README,
# "Before the first plan"): tag name -> id. A tag left out is created. After
# the first apply the entries can stay (importing an already-managed resource
# is a no-op) or be removed.
locals {
  existing_tag_ids = {
    # "inventory-sync" = 1
  }
}

import {
  for_each = local.existing_tag_ids

  to = netbox_tag.tags[each.key]
  id = each.value
}
