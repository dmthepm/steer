# Living alerts with `steer alert` (phase 7)

An Alert is one card per problem. Each run of a check calls `steer alert` with the same `--key`; Steer updates that card in place, pushes only when it opens or escalates, and marks it resolved in place when the problem clears. Cards never stack.

This works for any business and any source: servers, backups, billing, a store, ad spend, bookings, inventory, cron jobs. Steer needs only the command; the check itself is any script.

Gate: `steer doctor --phase alerts` (a test alert opened and resolved in place, one card per key, a schedule exists, no credentials in the Steer config).

## The command

```bash
steer alert --key disk:root --severity watch \
  --subject "Root disk at 91%" \
  --body "The root disk is filling up; tonight's backup may fail." \
  --metric used=91% --metric free=8GB \
  --link "Runbook=https://example.com/runbooks/disk" --send

steer alert --key disk:root --resolve --send
```
- `--key source:id`: stable per problem (`backup:nightly`, `shop:checkout-errors`, `ads:daily-spend`, `cron:invoice-run`).
- `--severity watch|urgent|resolved`: `urgent` (high-priority push) only when waiting until morning loses money, data or service; `watch` when someone must act but it can wait; otherwise `--quiet`, or no alert. `--resolve` keeps the card's facts and marks it resolved.
- `--quiet`: nothing is needed from the operator, so the card never reaches the phone. Drop it once they must act, and that update pushes.
- `--metric k=v`: shown under `## Metrics`. Plain values only, never secrets.
- `--owner <workspace>` routes it to another workspace; replies go to that workspace's orchestrator.

## Step 1: choose monitors with the human

Send the choice as a `steer ask` card (Steer is live by now). Offer what fits their business, for example:
- Software or servers: disk, backups age, service down, certificate expiry, error rate.
- Store or bookings: failed checkouts, payout delayed, stock below a threshold.
- Marketing or finance: daily ad spend over budget, failed card charge, invoice run missed.

## Step 2: write each check as a tiny script

Each check decides watch / urgent / clear and calls `steer alert`. Example:
```bash
#!/bin/sh
used=$(df --output=pcent / | tail -1 | tr -dc '0-9')
if [ "$used" -ge 95 ]; then sev=urgent; elif [ "$used" -ge 85 ]; then sev=watch; else sev=; fi
if [ -n "$sev" ]; then
  steer alert --key disk:root --severity "$sev" --subject "Root disk at ${used}%" \
    --body "The root disk is filling up." --metric used="${used}%" --send
else
  steer alert --key disk:root --resolve --send 2>/dev/null || true
fi
```
`--resolve` on a key that never fired exits non-zero; the `|| true` keeps the script quiet.

## Step 3: schedule it

- Linux: a `systemd --user` timer whose service name contains `alert`, or a `crontab -e` line that runs the script.
- macOS: a LaunchAgent with `StartInterval`, or cron.

## Secrets

Steer stores no third-party credentials. A check that needs an API token reads it from its own store: SOPS + age (free, open source, the default) or a password-manager service account (optional). Send the token-creation step to the human as a `steer action` card with numbered steps; the token never appears in a card, a chat or the Steer config.

## Optional adapter: Sentry (software projects)

Sentry is one source among many. A small poller lists unresolved Sentry issues per project and calls `steer alert --key sentry:<SHORT-ID> --severity urgent|watch` with `--metric events=N --metric users=N` and a `--link` to the issue; it calls `--resolve` when Sentry marks the issue resolved. Its auth token lives in SOPS + age next to the poller. Cards from `steer alert` show no Sentry-specific buttons; only cards from a Sentry integration that sets `source: sentry` do.
