# curt

Storage and domains for [curt](https://github.com/rtrox/curt), a URL shortener on Cloudflare
Workers: its D1 database and KV namespace (both with `prevent_destroy`), and the
hostnames its Workers answer on. Wrangler declares no routes or domains.

Applied by CI on merge (`ci-apply`), after `foundation`, which makes its
Cloudflare token. From the laptop:

```sh
task tf:apply STACK=curt
```

The outputs are the two IDs curt's Wrangler configuration needs (it also needs
the Cloudflare account ID).

## Tokens

Foundation's `curt_tokens.tf` makes two, in Doppler `tf-at-home/prd`:

| Key | For | Reaches it |
| --- | --- | --- |
| `CLOUDFLARE_CURT_TOKEN` | this stack | `task tf:*` |
| `CURT_ANALYTICS_CLOUDFLARE_TOKEN` | the admin Worker's `AE_TOKEN` | by hand, as a Worker secret |

The first is reissued every 90 days by a foundation apply. The second is copied
by hand, so it only changes on purpose:
`task tf:apply STACK=foundation -- -replace=cloudflare_api_token.curt_analytics`.
That deletes the old token, so metrics stop until the new one is copied.

Foundation's `curt_backups.tf` also makes `CURT_D1_EXPORT_TOKEN` (D1 Write,
account-wide; copied by hand as the admin Worker's `D1_EXPORT_TOKEN`) and
manages the `curt-backups` R2 bucket the Worker writes nightly D1 exports to
(`d1/<date>.sql`, deleted after 30 days).

`curt_backups.tf` also makes `CURT_BUILDS_TOKEN` for the Workers Builds of both
Workers, admin and redirect (pasted by hand into each one's build settings; no
expiry). Once both use it, delete any "Workers Builds" token Cloudflare created
for them (it carries R2, KV and Routes write). It can deploy a
Worker, so a deployed Worker could bind any R2 bucket and read, overwrite or
delete its objects: `tofu-state` (encrypted; copied nightly to B2 with a 90-day
compliance lock) and `curt-backups` (plaintext D1 dumps, no off-site copy). It
can also replace or delete any Worker in the account and set its secrets, and
D1 Write is account-wide. An accepted risk. It has no R2, KV or Routes write.
No token goes to curt's GitHub repo.

pocket-id's client and groups are in `clusters/mini-services`. The zones (trx.fm,
rmt.dev, trxl.ink), their WAF and rate-limit rules and DNSSEC are the `dns`
stack's. Adding a short domain takes four places: `custom_domains` here,
`curt_zones` in foundation, `short_links = true` in the dns stack's
`zones.tf`, and curt's `DOMAINS` setting.
