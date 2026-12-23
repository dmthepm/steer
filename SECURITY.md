# Security Policy

Steer runs on your own machine and holds an auth token, push keys and the text of your agents' cards, so security reports are taken seriously.

## Reporting a vulnerability

Please report privately. Do not open a public issue, discussion or pull request for a security problem.

1. Go to the [Security tab](https://github.com/dmthepm/steer/security) of this repository.
2. Choose **Report a vulnerability**. This opens a private report: it is not public, and it is visible to you, to the repository's maintainers and to anyone they add to the advisory.

A useful report says:

- which part is affected (the server, the `steer` CLI, the phone PWA, the Herdr Desktop mod, or the outage watchdog under `edge/`),
- the release or commit you tested (`steer version`),
- the steps to reproduce it, and what an attacker gains.

Leave out real tokens, keys, hostnames and card contents. Read any command output before you paste it: `steer doctor` reports include workspace names, URLs and paths, so replace anything you would not post in public.

## Supported versions

Security fixes are made for the latest release only. When a report is confirmed, the fix ships in a new release and the advisory names the first release that contains it. Update to that release or a newer one; earlier releases do not get separate fixes.

`steer update-check --json` compares your install with the latest release when it can tell which release you run. On a checkout of some other commit it reports `"comparison_known": false`; compare `steer version` with the advisory yourself in that case. The update steps are in the [steer-setup skill](skills/steer-setup/SKILL.md#updating-to-a-new-steer-release).

## What Steer defends against

The design and its limits are described in the [Security Model](docs/REFERENCE.md#security-model) section of the reference: loopback binding by default for live use (the demo accepts nothing else, and a wildcard bind is always refused), token custody, a strict content security policy, fail-closed file reads, SSRF-safe feed fetching, sandboxed rendering, secret screening, delivery fencing and reply delivery checks. A report that shows one of those claims does not hold is exactly what this policy is for.

Reply delivery checks are observations made before the send, repeated once just before it: Herdr reports a live terminal under the exact name with an allowed agent app, the foreground Herdr reports is not a shell, and the foreground process runs as your user with the same start time at each check. They are not a defence against code that already runs as your own OS user: such code can edit your agents, settings and `PATH` directly. On a single-user install (every Mac, and a Linux box with one login) Steer therefore does not inspect where an agent's executable is installed. A multi-user Linux install keeps an install-folder check for its local agents and a peer-UID-checked gate for the others.

Known gap: after the last check, only idle and working sends are guarded atomically, by Herdr refusing the paste if the agent left that state. Herdr's send can only require `idle` or `working`, so two kinds of send carry no atomic guard: a reply to an agent that reports `done`, and a rescue request to a rescuer that reports `ready`. If a shell takes the foreground in that short window, the text can reach the shell.

If you run the optional outage watchdog, note what the Worker holds on your behalf and how to rotate it: see [`edge/watchdog/README.md`](edge/watchdog/README.md).
