# Steer

**Stop walking back to your desk for five-second questions.**

You put your AI agents to work and go make lunch. Two minutes later one of them hits a yes-or-no question, and there it sits until you come back. Another froze an hour ago. You'd have to click through ten terminal windows to find out which, and your weekly limit has been draining the whole time.

With Steer, an agent that needs you sends one short card to your phone. Tap an answer and it gets back to work. You can finish your sandwich.

Free and open source. It runs on your own Linux or macOS computer.

<img src="docs/screenshots/demo-deck-dither.png" alt="A decision card with A, B and C options, one of them recommended" width="320">

## Try it with pretend agents

You need Git and Python 3.11 or newer. The demo installs nothing else.

```bash
git clone https://github.com/dmthepm/steer.git
cd steer
python3 deck_pwa.py --demo
# Wait for "Steer demo ready", then open http://127.0.0.1:8787 and answer a sample card
```

It stays on your computer and uses sample data that's thrown away afterward.

## What gets easier

- **Answering.** A card is a decision, a step only you can do, some news, or an alert that keeps itself current. Tap a choice, dictate a reply, attach a screenshot, or snooze it until later. If you lose signal, your answer sends when you reconnect.
- **Spotting the stuck one.** One screen lists your agent teams with the worst at the top. During setup you can also pick a helper agent to check on a frozen one before you get involved.
- **Pacing your limits.** See how much of your AI subscriptions is left while there's still time to slow down.
- **Looking after the computer.** Turn on Host pressure watch and Steer asks an agent to step in when memory or storage runs low. You hear about it if no agent can help. On a Mac it watches storage and load.
- **Clearing out old sessions.** `steer sessions stale` lists the ones that look finished, with the memory each is holding. Closing them is your call.
- **Keeping it yours.** Your cards, replies and settings live in one file on your own hardware.

| Teams | Card and reply | Reader |
| :---: | :---: | :---: |
| ![Your agent teams, each with its status and priority](docs/screenshots/demo-live-teams.png) | ![A card open with the reply box below it](docs/screenshots/demo-detail-dock.png) | ![An article open in the reader](docs/screenshots/demo-reader.png) |

When nothing needs you, the deck can show an article to read or a nudge to go outside.

## Put your own agents on it

**Steer requires Herdr (`hc`).** [Herdr](https://github.com/herdrdev/herdr-core) keeps your agents running and carries your replies back to them.

The easiest way in is to hand [`skills/steer-setup/SKILL.md`](skills/steer-setup/SKILL.md) to your coding agent. It asks you a few questions and does the typing. If you'd rather do it yourself, `./steer init` creates everything, `steer doctor` tells you what to fix, and the [manual setup](docs/REFERENCE.md#manual-setup) has every step.

Your Mac is fine for a trial, but agents pause when the lid closes. To keep them working all day, put them on a small Linux computer at home: [Try It on Your Mac. Live on a Home Lab.](docs/HOME-LAB.md)

## What a tap can approve

A tap approves only the work on that card. Spending, messages to other people, deletion, releases and price changes each need their own approval.

## The details

- [Reference](docs/REFERENCE.md): every feature, the commands and skills, Herdr Desktop, and the [security model](docs/REFERENCE.md#security-model)
- [Operator notes](docs/OPERATIONS.md) for running it day to day, and the [design guide](docs/DESIGN.md)
- [Contributing and tests](CONTRIBUTING.md), and [how to report a vulnerability](SECURITY.md)

Built by Devon, who got tired of the walk. [MIT licensed](LICENSE).
