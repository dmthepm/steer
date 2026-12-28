# Steer outage watchdog (Cloudflare Worker)

Steer runs on one machine at home. If that machine loses power or internet, it cannot tell you so.
This tiny Worker can: your home host sends it a signed heartbeat every minute, and when the heartbeats
stop, the Worker sends a Web Push notification straight to your phone.

| Notification | When |
|---|---|
| **Your home computer went offline** | no heartbeat for `OUTAGE_THRESHOLD_SEC` (default 300s) |
| **Steer has stopped answering** | heartbeats arrive, but Steer's readiness check (`/api/health`) has failed on 2+ timer runs over `UNHEALTHY_THRESHOLD_SEC` (default 120s) |
| **Your home computer is back** / **Steer is working again** | the next healthy beat after either alert |

It is watchdog-only. **No card content ever leaves home.** The Worker sees six fields per beat
(`host_id`, `boot_id`, `seq`, `deck_ok`, `sent_at`, `nonce`) and stores your phone's push subscription.
It has no mailbox, no queue of your decisions, and no route back into your home network.

**The outage page.** Tapping an alert opens a small page on the Worker, so it works while home is dark: whether the
computer is back, when it was last heard from, what to do, and the last five outages. The length of an outage counts
from the last time the computer was heard from. Afterwards Steer shows the same outage and length.

Zero runtime dependencies: `worker.js` + `webpush_cf.js` use only Web Crypto. Free plan friendly.

## Files

| File | What |
|---|---|
| `worker.js` | routes, state machine, durable push queue, cron |
| `webpush_cf.js` | RFC 8291 / RFC 8188 encryption and RFC 8292 VAPID, pure `crypto.subtle` |
| `schema.sql` | D1 tables: `hosts`, `nonces`, `subscriptions`, `pending_pushes`, `outages` |
| `wrangler.toml` | template: D1 binding, `*/1 * * * *` cron, placeholders only |
| `test_watchdog.mjs` | `node --test edge/watchdog/test_watchdog.mjs` (Node >= 22.13, no npm install) |
| `../../watchdog_heartbeat.py` | home-side sender, readiness check, doctor (stdlib only) |

## Setup

You need a Cloudflare account (Free plan is enough), `wrangler` 4.x, and a Steer install with push enabled
(so `~/.local/state/desk/vapid.json` exists and your phone has subscribed once).

**1. Create the database and apply the schema**

```bash
cd edge/watchdog
wrangler d1 create steer-watchdog          # paste the printed database_id into wrangler.toml
wrangler d1 execute steer-watchdog --remote --file=schema.sql
```

**2. Fill in `wrangler.toml` vars**

- `WATCHDOG_HOST_ID`: a short label such as `home` (the sender must use the same value).
- `VAPID_PUBLIC_KEY`: the `public_b64u` value from your Steer `vapid.json` (public, not a secret).
- `VAPID_SUBJECT`: a `mailto:` address you read. Push services use it to contact you.

**3. Create and load secrets (nothing is ever printed)**

```bash
python3 watchdog_heartbeat.py --init-secrets   # creates two 0600 files in ~/.local/state/desk
wrangler secret put WATCHDOG_HEARTBEAT_SECRET < ~/.local/state/desk/watchdog-heartbeat.secret
wrangler secret put WATCHDOG_ADMIN_TOKEN      < ~/.local/state/desk/watchdog-admin.token
python3 -c 'import json,sys; sys.stdout.write(json.load(open(sys.argv[1]))["private_pem"])' \
  ~/.local/state/desk/vapid.json | wrangler secret put VAPID_PRIVATE_KEY
```

`VAPID_PRIVATE_KEY` accepts the PKCS#8 PEM Steer stores, a P-256 JWK, or a base64url private scalar.
The Worker derives the public key from it and refuses to send if it does not match `VAPID_PUBLIC_KEY`.

**4. Deploy**

```bash
wrangler deploy
```

One-click alternative: a public fork can use the Deploy to Cloudflare button,
`https://deploy.workers.cloudflare.com/?url=https://github.com/<owner>/<repo>/tree/main/edge/watchdog`.
It provisions the D1 binding; you still apply `schema.sql` and set the three secrets above.

**5. Point the home host at it**

Create `~/.local/state/desk/watchdog.env` (mode `0600`):

```
WATCHDOG_URL=https://steer-watchdog.<your-subdomain>.workers.dev
WATCHDOG_HOST_ID=home
```

Run the sender from its own 60-second timer, never from the Steer sync tick (a slow sync must not look like
an outage). systemd user units:

```ini
# ~/.config/systemd/user/steer-heartbeat.service
[Service]
Type=oneshot
TimeoutStartSec=35
ExecStart=/usr/bin/python3 %h/steer/watchdog_heartbeat.py

# ~/.config/systemd/user/steer-heartbeat.timer
[Timer]
OnBootSec=30s
OnUnitActiveSec=60s
AccuracySec=5s
[Install]
WantedBy=timers.target
```

On macOS use a LaunchAgent with `StartInterval` 60.

**6. Opt in to cloud push, then test**

```bash
python3 watchdog_heartbeat.py --sync-subscriptions   # sends your phone's push subscription(s), max 4
curl -X POST -H "Authorization: Bearer $(cat ~/.local/state/desk/watchdog-admin.token)" \
  https://steer-watchdog.<your-subdomain>.workers.dev/admin/test-push
python3 watchdog_heartbeat.py --status                # fingerprints, last beat, last cron, problems
```

The test notification arrives within about a minute (the next cron tick). Then drill the real thing:
stop the heartbeat timer, wait for **Your home computer went offline**, start it again, wait for **Your home computer is back**.

## Upgrading an existing Worker

Apply the schema first: it only adds what is missing. A new Worker on an old database cannot record an outage, so
it would not alert you either.

```bash
wrangler d1 execute steer-watchdog --remote --file=schema.sql
wrangler deploy
```

Then send the test push from step 6 and tap it: it must open the outage page. Steer must have been opened once on
that phone since the upgrade, because the app itself saves the page's address.

## Keeping the alerts working

After an accepted beat the sender checks the Worker every ten minutes, and at once when this host's phone list
changed. It registers changed phones again by itself, but only after you opted in with `--sync-subscriptions`, and it
never replaces the Worker's list with an empty one. If alerts cannot reach your phone for two checks in a row, Steer
raises one card, and closes it when they can. The result is kept in `~/.local/state/desk/outage-alerts.json`.

## Security model

**What the Worker holds.** Your VAPID private key, your phone's push subscription endpoint(s) and keys,
the heartbeat secret, and an admin token. It never holds card text, workspace names, or the Steer token.

**VAPID key custody boundary.** A phone's push subscription is bound to one VAPID key. To push while home
is dark, the Worker must hold the same private key your home Steer uses. Anyone who steals the Worker's
secrets can therefore send notifications to your phone that look exactly like Steer's own alerts, and can see
when your host goes quiet. They cannot read cards, inject decisions, or reach your home network.
Steer's service worker treats push data as display text only: a tap opens `/` or a same-origin
`/?card=CODE`, or for an outage alert its own `/?outage=1`, which the service worker answers by moving on to
the page address Steer itself saved while you were signed in, never a URL taken from the push. Deleting the Worker does **not** revoke a stolen key.

**Cloud push is a separate, explicit consent.** Nothing is sent to Cloudflare until you run
`--sync-subscriptions`. Agreeing to watchdog alerts is not agreeing to any cloud mailbox; there is none.

**Revocation / rotation.** Rotate the VAPID key at home, unsubscribe and re-subscribe on the phone, then
update `VAPID_PRIVATE_KEY` + `VAPID_PUBLIC_KEY` on the Worker and re-run `--sync-subscriptions`. Sync is
refused (`409 vapid_mismatch`) unless the subscriptions were minted under the Worker's current key, and
queued pushes for subscriptions bound to an old key are retired rather than sent. `--status` compares the
local and Worker key fingerprints. Emergency revocation means replacing the phone's subscription.

**Heartbeat authentication.** HMAC-SHA256 over `"steer-watchdog-v1\nPOST\n/heartbeat\n" + body` with a
secret bound to the one configured `WATCHDOG_HOST_ID`. Before touching D1 the Worker checks size (4 KB),
strict field syntax, the signature (constant time), the host id, and `|now - sent_at| <= 90s`.
Clock skew gets its own `401 clock_skew` so the sender logs "fix NTP" instead of everyone assuming a power cut.
In D1, the nonce insert and the host update commit in one batch: a replayed nonce rolls back everything.
`seq` must increase within a session; a new session (`boot_id`, e.g. after reboot) must carry a newer `sent_at`.
Each retry uses a fresh sequence, timestamp, nonce and signature. Its signed nonce carries the retry
offset so the Worker counts the shared readiness sample once even when a previous reply was lost.

**Admin and status.** `POST /admin/*` needs `Authorization: Bearer <WATCHDOG_ADMIN_TOKEN>` (constant-time
compare, checked before the body is read). `GET /status` takes that bearer or an HMAC-signed timestamp
and returns only `host_id, state, last_beat_at, deck_ok, last_cron_at, vapid_fingerprint, vapid_ok,
active_subscriptions, pending_pushes, last_outage, server_time`.

**The outage page needs no sign-in**, because home may be dark. Its address ends in a 43-character key derived from the
heartbeat secret, a wrong key gets the same 404 as any unknown path, and the page shows times and advice only: no host
name, no key, nothing from your cards. Anyone you give the address to can see when your computer is offline. Changing
the heartbeat secret changes the address. Cloudflare's own request logs in your account include it.

**No SSRF.** Push endpoints must be `https`, default port, no userinfo, no fragment, and an exact or
dot-boundary subdomain of `push.apple.com`, `fcm.googleapis.com`, `updates.push.services.mozilla.com`,
`push.services.mozilla.com` or `notify.windows.com` (only WNS may carry a single `token` query parameter).
The allowlist is checked at sync and again before every send. Outbound fetches use `redirect: "error"`,
a 4s timeout and read at most 2 KB of the response. Max 4 subscriptions.

## Delivery guarantees (and their limits)

- Every state transition writes its `pending_pushes` rows in the **same D1 batch** as the `hosts` update,
  guarded by a fresh `transition_id` CAS token, so a crash after the transition cannot lose the alert and a
  losing concurrent writer cannot add duplicates.
- The cron sends due rows under a lease (no double send from overlapping ticks), marks `accepted_at` only on
  HTTP 201/202, disables a subscription on 404/410, and retries 429/5xx/network errors with backoff
  60s, 120s, 240s, 480s (or a longer `Retry-After`, capped at 900s), up to 5 attempts.
- All notifications for one incident share the tag `steer-watchdog-<host_id>-<incident_id>` and an RFC 8030
  `Topic`, so the phone shows one notification per incident and retries replace rather than stack.
- State always reflects the truth; notifications are throttled separately. Recovery retires unsent
  offline alerts, and "back online" is sent only to devices that may have seen the offline alert.
- Push TTL is 300s for alerts and 600s for recovery, so a delayed "Your home computer went offline" cannot surface long after
  you are back.
- Push-service acceptance is not proof the phone displayed it. Cron triggers can take up to 15 minutes to
  propagate after a deploy, and the default eligibility threshold is 300s. Keep an independent
  backstop (for example an email check) until this has proven itself.

## Budgets

- **CPU (Free plan: 10 ms per invocation, cron included).** One outage tick for 4 subscriptions on 4
  different push services (VAPID import, 4 encryptions, 4 JWTs) measures ~3.5 ms CPU p50 in Node, which
  over-counts by including WebCrypto worker threads. `test_watchdog.mjs` asserts it.
- **D1 writes (Free plan: 100k rows/day, index writes included).** About 9k/day for one host: see the header
  of `schema.sql`.
