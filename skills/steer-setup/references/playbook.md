# Getting the most out of Steer (phase 8 tour)

Run the tour on the setup itself: four real cards about this install, answered from the phone. Syntax and writing rules are in the `steer-card` skill; this file says which primitive to reach for and why.

## The tour

1. **Decision**: `steer ask` with two or three `--opt` choices that matter, for example which monitors to add first. Mark your recommendation `rec`.
2. **Action**: `steer action` for a real human step left over, for example `loginctl enable-linger` or approving a Herdr key merge. Numbered `--step`s, a `--hint` such as `~60s`.
3. **FYI**: `steer notice` summarising what is now installed and green.
4. **Alert**: `steer alert --key setup:test`, then `--resolve` it so the human sees a card change in place.

Each reply reaches you through `hc`. Confirm you received all four before calling the tour done.

## Pick the primitive

- Needs a choice → Decision. A status report sent as a question bounces in pre-flight.
- Needs hands → Action. Never fake an Action with A/B buttons.
- Needs nothing → FYI. Batch small news into one card.
- A condition that persists and changes → Alert, one key per problem.

## Habits that keep the queue calm

- One card per topic: set `--topic` so refreshes replace the old card, and `--closes` when a new card supersedes old ones.
- Acknowledge Waiting rows with `steer ack <CODE> "status"` instead of sending a new card; `--done` clears it silently.
- Workspace Catch-Up in the app summarises a workspace on demand; send fewer FYIs.
- When the queue hits zero the Balance Deck shows one off-screen suggestion; the `balance-deck-curate` skill refreshes it weekly from the human's votes.
- Charts beat paragraphs for numbers: see `steer-visual`.
