# network/apartment

The apartment MikroTik router. Shared prep (CA, API users and policies, Doppler
keys, TLS) is in [../README.md](../README.md); read it first. The key is
`ROUTEROS_APARTMENT`.

## Import layers

Each layer is zero-diff before the next starts:

1. DHCP servers and DNS settings (including the DNS servers handed out).
2. Static leases, rewritten from the inventory.
3. VLANs and addresses.
4. Firewall rules, last.

The apartment's DHCP now runs as Kea on ns3 and ns4 (#2556), so for this router
the DHCP server and lease layers become its DHCP relay to them.

## First import: laptop

The first import is applied from the laptop (`task tf:plan|apply
STACK=network/apartment`, run by the lead with the owner's approval of each
command), never by CI. A bad firewall change can cut off the runner, and CI
would then be unable to repair it.

## Auto-revert guard (a later PR)

Before a firewall or address change, the stack schedules a RouterOS script that
restores the backup in 10 minutes unless cancelled. Found Dec 7: this router's device-mode is `home`, which disables `scheduler`,
`container` and `fetch`, so the guard cannot work until someone changes the
device mode in person (`/system/device-mode/update`, then the reset button or a
power cycle within minutes).
