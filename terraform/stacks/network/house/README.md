# network/house

The house MikroTik router. Shared prep (CA, API users and policies, Doppler
keys, TLS) is in [../README.md](../README.md); read it first. The key is
`ROUTEROS_HOUSE`.

## Import layers

Each layer is zero-diff before the next starts:

1. DHCP servers and DNS settings (including the DNS servers handed out).
2. Static leases, rewritten from the inventory.
3. VLANs and addresses.
4. Firewall rules, last.

## First import: laptop

The first import is applied from the laptop (`task tf:plan|apply
STACK=network/house`, run by the lead with the owner's approval of each
command), never by CI. A bad firewall change can cut off the runner, and CI
would then be unable to repair it.

## Auto-revert guard (a later PR)

Before a firewall or address change, the stack schedules a RouterOS script that
restores the backup in 10 minutes unless cancelled. The house router's device mode is not yet checked. If it is `home` like the
apartment's, the guard needs the same in-person change, which likely moves this
import to the move back.
