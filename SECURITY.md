# Security Policy

Steer runs on your own machine and holds an auth token, push keys and the text of your agents' cards, so security reports are taken seriously.

## Reporting a vulnerability

Please report privately. Do not open a public issue, discussion or pull request for a security problem.

1. Go to the [Security tab](https://github.com/dmthepm/steer/security) of this repository.
2. Choose **Report a vulnerability**. This opens a private advisory that only the maintainer can see.

A useful report says:

- which part is affected (the server, the `steer` CLI, the phone PWA, the Herdr Desktop mod, or the outage watchdog under `edge/`),
- the release or commit you tested (`steer version`),
- the steps to reproduce it, and what an attacker gains.

Leave out real tokens, keys, hostnames and card contents. `steer doctor --json` never prints secrets, but read any output before you paste it.

## Supported versions

Fixes ship in a new release. Only the latest release is supported, so the fix for any report is to update to the newest release tag. `steer update-check --json` tells you whether you are behind, and the update steps are in the [steer-setup skill](skills/steer-setup/SKILL.md#updating-to-a-new-steer-release).

## What Steer defends against

The design and its limits are described in the [Security Model](README.md#security-model) section of the README: loopback-only binding, token custody, a strict content security policy, fail-closed file reads, SSRF-safe feed fetching, sandboxed rendering, secret screening and delivery fencing. A report that shows one of those claims does not hold is exactly what this policy is for.

If you run the optional outage watchdog, note what the Worker holds on your behalf and how to rotate it: see [`edge/watchdog/README.md`](edge/watchdog/README.md).
