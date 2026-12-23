# Steer

Steer helps you run a team of AI agents on your own computer, and keeps that computer healthy too.

When an agent needs a decision, your phone gets one short card. You tap an answer, and the agent carries on.

Runs on Linux and macOS · Python and SQLite, no build step · MIT

## Try the demo

You need Git and Python 3.11 or newer. Nothing else is installed, and no agents are needed.

```bash
git clone https://github.com/dmthepm/steer.git
cd steer
python3 deck_pwa.py --demo
# Wait for "Steer demo ready", then open http://127.0.0.1:8787 and answer a sample card
```

The demo stays on your own computer and uses throwaway sample data.

<img src="docs/screenshots/demo-deck-dither.png" alt="A decision card with A, B and C options, one of them recommended" width="320">

## What it does

- **Asks you only what needs you.** Agents send four kinds of card: a decision, a step only you can do, news, and an alert that updates in place. Tap, dictate, attach a screenshot, or snooze.
- **Works from your phone, even offline.** It installs on your Home Screen, and answers you give without a signal are sent when you reconnect.
- **Shows how every team is doing.** One screen lists your agent teams, worst first: waiting on you, down, stalled, working, or quiet, with how much of your AI subscriptions is left.
- **Watches the computer.** Turn on Host pressure watch and agents are asked to act when memory or storage runs low. You hear about it only when no agent can help. On a Mac it watches storage and load.
- **Finds finished sessions.** `steer sessions stale` lists agent sessions that look done, with their age, memory and owner. It never closes anything.
- **Stays yours.** Cards, replies and settings live in one SQLite file on your hardware.

| Teams | Card and reply | Reader |
| :---: | :---: | :---: |
| ![Your agent teams, each with its status and priority](docs/screenshots/demo-live-teams.png) | ![A card open with the reply box below it](docs/screenshots/demo-detail-dock.png) | ![An article open in the reader](docs/screenshots/demo-reader.png) |

## Set it up

**Steer requires Herdr (`hc`).** [Herdr](https://github.com/herdrdev/herdr-core) keeps your agents running and carries your replies back to them.

The easiest way is to give your coding agent [`skills/steer-setup/SKILL.md`](skills/steer-setup/SKILL.md) and let it interview you. By hand, `./steer init` creates everything and `steer doctor` tells you what to fix; the steps are in the [manual setup](docs/REFERENCE.md#manual-setup).

A Mac is fine for trying it. For agents that stay up all day, use a small Linux computer at home: [Try It on Your Mac. Live on a Home Lab.](docs/HOME-LAB.md)

## Learn more

- [Reference](docs/REFERENCE.md): every feature, the CLI and skills, Herdr Desktop, and the [security model](docs/REFERENCE.md#security-model)
- [Operator notes](docs/OPERATIONS.md) and [design guide](docs/DESIGN.md)
- [Contributing and tests](CONTRIBUTING.md) and [reporting a vulnerability](SECURITY.md)

A tap approves only the work on that card. Spending, messages to other people, deletion, releases and price changes need their own approval.

Built by Devon, who was tired of walking back to the desk for five-second questions. MIT licensed.
