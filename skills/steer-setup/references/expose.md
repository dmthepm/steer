# Expose Steer to the phone (phase 3)

The server listens on `127.0.0.1:8787` only. Something on the same machine terminates TLS and proxies to it. Pick one branch; Tailscale Serve is the default because it needs no open ports and no certificates to manage.

Gate for every branch: `steer doctor --phase expose` (add `--url https://...` for Caddy or nginx). It passes when the HTTPS URL answers `401` without a token and Funnel is off.

## Branch A: Tailscale Serve (default)

Human, once per tailnet:
1. On this machine run `tailscale up` and finish the browser login.
2. In the Tailscale admin console, turn on MagicDNS and HTTPS certificates.

Agent:
```bash
tailscale serve --bg 8787
tailscale serve status
```
The first `serve` may print an approval URL; hand it to the human. The phone URL is the `https://<machine>.<tailnet>.ts.net` line from `tailscale serve status`.

**Funnel is the public internet.** Steer stays tailnet-only, so leave `tailscale funnel` unused. Doctor fails while any Funnel route is on; `tailscale funnel reset` clears it.

## Branch B: Caddy (own domain, public DNS)

Use when the operator already runs Caddy or wants a real domain. Put Steer on a hostname nobody guesses, and keep the bearer token as the only key.
```caddyfile
steer.example.com {
	reverse_proxy 127.0.0.1:8787
}
```
Then `steer doctor --phase expose --url https://steer.example.com`.

## Branch C: nginx

```nginx
server {
    listen 443 ssl;
    server_name steer.example.com;
    # ssl_certificate / ssl_certificate_key from your ACME client
    client_max_body_size 30m;
    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```
Then `steer doctor --phase expose --url https://steer.example.com`.

## Rules for every branch

- Proxy to `127.0.0.1`, never to a LAN or tailnet IP; the server refuses wildcard binds anyway.
- HTTPS only. iOS push and Add to Home Screen need a secure origin.
- If the port changed (`steer init --port`), use the same port here and pass `--port` to doctor if no service file exists.
