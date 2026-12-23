# Hands the Proxmox VMs' internal records to the proxmox stack (#2919), which
# imports them (proxmox/dns.tf): this stack forgets them and Knot keeps them.
# A `removed` block takes only a whole resource, so each instance is first
# moved out of the loops into a resource that no longer exists, and that one is
# removed with destroy = false. The plan shows 6 to forget and nothing to
# destroy (a forget waits for the owner's approval in tofu-apply-gated).
#
# Delete this file, with the proxmox stack's import blocks, only once both
# stacks plan "No changes" on main: deleted before this stack's forget has
# applied (a rejected approval, a skipped run), it would plan 6 destroys of
# records the proxmox stack now owns.

moved {
  from = dns_a_record_set.internal_host["runner.rtrox.io"]
  to   = dns_a_record_set.vm_handoff["runner.rtrox.io"]
}

moved {
  from = dns_a_record_set.internal_host["knot-primary.rtrox.io"]
  to   = dns_a_record_set.vm_handoff["knot-primary.rtrox.io"]
}

moved {
  from = dns_a_record_set.internal_host["devvm.rtrox.io"]
  to   = dns_a_record_set.vm_handoff["devvm.rtrox.io"]
}

# PTRs are keyed by address: runner, devvm, knot-primary.
moved {
  from = dns_ptr_record.internal["172.21.1.30"]
  to   = dns_ptr_record.vm_handoff["172.21.1.30"]
}

moved {
  from = dns_ptr_record.internal["172.21.1.31"]
  to   = dns_ptr_record.vm_handoff["172.21.1.31"]
}

moved {
  from = dns_ptr_record.internal["172.21.99.5"]
  to   = dns_ptr_record.vm_handoff["172.21.99.5"]
}

removed {
  from = dns_a_record_set.vm_handoff

  lifecycle {
    destroy = false
  }
}

removed {
  from = dns_ptr_record.vm_handoff

  lifecycle {
    destroy = false
  }
}
