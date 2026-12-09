# Adopt tags that already exist in NetBox (created by ansible/netbox/sync.yaml
# and import_macs.py). An import block needs NetBox's numeric id, which isn't
# known here, so it is filled in by hand: tag name -> id (read from NetBox).
# A tag left out is created. After
# the first apply the entries can stay (importing an already-managed resource
# is a no-op) or be removed.
locals {
  existing_tag_ids = {
    "dhcp"           = 3
    "gateway"        = 2
    "inventory-sync" = 1
    "mac-import"     = 34
    # managed-by-terraform and ansible-managed don't exist yet: created.
  }
}

import {
  for_each = local.existing_tag_ids

  to = netbox_tag.tags[each.key]
  id = each.value
}
