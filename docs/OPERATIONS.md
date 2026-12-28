# Operator Notes

Reference notes for running Steer day to day. Setup itself is in the [reference](REFERENCE.md#manual-setup) and the [steer-setup skill](../skills/steer-setup/SKILL.md).

## Local delivery and phone diagnostics

Local agent app aliases share one allowlist. `runtime.local_apps` can restrict it to
canonical names (`claude`, `codex`, `antigravity`). Shells remain refused. Delivery
checks Herdr's report (live terminal, exact name, allowed app, a foreground that is
not a shell) and the foreground process's owner and start time, again just before
the send. Codex on Linux hides its executable, so Herdr reports no foreground for it:
delivery then requires the terminal's own process to be yours, named codex, in the
terminal's foreground group and still hiding its executable, and on a multi-user
install the binary its launch command names must pass the install-folder check, so
start Codex there by absolute path rather than from a shell. A multi-user Linux install also checks the agent's executable against
reviewed install folders; `runtime.local_app_roots` adds folders to that check and
does nothing on a single-user install. Doctor checks each local workspace with the
same verifier as delivery.
Unverifiable targets consume delivery retries and become held; queued deliveries
older than ten minutes warn in System health.

Set a public push contact with `steer init --vapid-contact mailto:ops@example.com`.
Existing installs keep their keys and automatically sync the VAPID subject to
`mail_subject`. Apple APNs rejects the legacy localhost contact with HTTP 403
BadJwtToken. `steer doctor --phase phone` shows the latest failed push timestamp
and a bounded protocol reason. `steer doctor --phase phone --test-push` sends one
harmless notification to each active subscription and reports HTTP status and a
safe reason. Arbitrary provider response text is redacted.

## Auto routing

Without `DESK_ROUTER_CMD`, Auto routes text to the configured primary workspace.
An explicit router command receives a JSON object on stdin with `text` and an
`owners` map of workspace descriptions. Within 30 seconds it must write a JSON
array, or an object containing a `routes` array. Each route uses
`{"action":"route","owner":"ops","text":"..."}`; a `clarify` action requests
clarification instead. No answer can lose text: a single destination gets the
original message, and a split stands only when its `text` slices, copied word for
word, hold the whole message. Otherwise Steer asks which workspace it is for, on a
card that keeps all of it. Failed custom commands retain that clarification behavior
and log their exit code; command output and message text stay out of logs.

## Native usage and Playbooks

Subscription usage bars use native, zero-token collection with `steer quota --write`;
enabled Playbooks run through `steer presets tick`. Follow the
[native collectors setup](../skills/steer-setup/references/native-collectors.md) for
Claude statusline capture and a Linux user timer or macOS LaunchAgent. Playbooks
run read-only preflights before waking a verified local agent, and record their
last run in the existing deck database.
