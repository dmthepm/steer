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

The design and its limits are described in the [Security Model](README.md#security-model) section of the README: loopback binding by default for live use (the demo accepts nothing else, and a wildcard bind is always refused), token custody, a strict content security policy, fail-closed file reads, SSRF-safe feed fetching, sandboxed rendering, secret screening and delivery fencing. A report that shows one of those claims does not hold is exactly what this policy is for.

If you run the optional outage watchdog, note what the Worker holds on your behalf and how to rotate it: see [`edge/watchdog/README.md`](edge/watchdog/README.md).
