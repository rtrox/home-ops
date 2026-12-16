# The NAS's Supermicro BMC `ADMIN` password (IPMI user 2). Generated here,
# written to Doppler hosts-at-home/prd, and set on the BMC by the Ansible
# truenas role (tasks/bmc.yaml, through ipmi.lan.update). See the README's "BMC
# password" section.
#
# TrueNAS accepts 8 to 16 characters with three of four classes (upper, lower,
# digit, special), and Supermicro BMCs are picky about symbols, so the set is
# small and safe in a JSON string and in a shell argument. No `-`: ipmitool
# (ours and the middleware's `user set password`) parses with getopt, which
# would read a password starting with `-` as options.
resource "random_password" "bmc_admin" {
  length           = 16
  min_upper        = 2
  min_lower        = 2
  min_numeric      = 2
  min_special      = 2
  override_special = "!#%+=_"
}

resource "doppler_secret" "truenas_bmc_password" {
  provider = doppler.hosts_at_home_prd

  project = "hosts-at-home"
  config  = "prd"
  name    = "TRUENAS_BMC_PASSWORD"
  value   = random_password.bmc_admin.result
}
