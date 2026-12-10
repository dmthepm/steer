# Operator-only CLI

These commands run as the operator, never from a workspace agent account. Agents use the `steer-card` skill.

## Remote read-only lookups (`--remote`, `--url`, `--token-file`)

On a laptop that is not the Steer host, `steer actions`, `steer open` and `steer show` read over HTTPS instead of a local snapshot. Every remote lookup is strictly read-only.

- `--remote` reads `~/.config/herdr-app/steer.json` plus the shared origin-keyed `herdr-steer` OS keyring entry (or a per-origin `0600` token file).
- `--url https://... --token-file <0600-path>` names the origin and token file directly.
- Custody is origin-bound: no ambient `STEER_TOKEN`, no proxies, no redirects, and the bearer is scrubbed from errors.

```bash
steer actions --remote
steer actions --url https://steer.example.ts.net --json
steer show PS14 --remote
```

## Mark an Action card Done (`steer done`)

After the operator finishes an Action card's steps on their own machine (often from the Herdr `Open shell` handoff), `steer done <CODE>` clears it with optional proof text. Steer stores the proof in Activity and wakes the originating orchestrator once. It uses the same custody as `--remote` lookups and is refused for workspace agent accounts: agents never close the operator's cards.

- **Action cards only, enforced twice:** the CLI fetches `GET /api/item/<CODE>` first and refuses (non-zero exit, nothing posted) unless `kind == "action"` and `status == "open"`; the server also rejects `decision="done"` on Decision, FYI and Alert cards with HTTP 400.

```bash
steer done A12 --remote --note "Rotated staging key; smoke tests green"
steer done A12 --url https://steer.example.ts.net --token-file <0600-path> --note-file proof.md
printf 'Rotated key\nSmoke tests: 14/14 green\n' | steer done A12 --remote --note-file - --json
```

## Provider stamp (`STEER_PROVIDER`)

The `ask`, `notice`, `action` and `ack` verbs stamp the sending agent's family when they send (`--send`): `claude`, `codex` or `gemini`, so Steer can show its mark and rotate `2nd opinion` / `Stress-test` to a different family. Detection needs no setup: a wrapper that knows better can export `STEER_PROVIDER=codex`, and `STEER_PROVIDER=none` turns the stamp off. `--out` and `--dry-run` output never carry it.

## Shared release for agent accounts

Multi-user installs publish one read-only Steer release (CLI and skills) that every agent account runs. `steer doctor --phase core` compares it with the Steer on this host and warns `shared.release` when it is stale or its files no longer match its `CONTENT-SHA256`; republish the release to clear it. Single-user installs have no shared release and skip the check.

## Release identification

`steer version` prints the installed VERSION marker or git short SHA. `steer version --json` returns the same identifier without an update check.
