# Decision study: template

Use this when a card asks the operator to choose a design, a behaviour or a policy. It is one 390px scroll. Fill each section with evidence you gathered yourself; a section you cannot fill with a screen, a chart, a table or a measured number is left out, not padded with prose.

## First screen (top 830 CSS px), always

1. **Eyebrow and stamp.** What this is about, and its state: `Proposal · not shipped`, `Shipped`, `Needs device proof`.
2. **The ask.** The card's question in one line, the options as short labels, the recommended one marked in the accent. The operator knows what they are deciding before they scroll.
3. **Verdict headline.** The recommendation as a sentence, not a topic.
4. **The strongest evidence starts here.** The one number, chart or frame that most justifies the recommendation, with its denominator and a line on what was counted.

## The pair, always

5. **`Today`, then `Proposed`.** The same content in the same frame at the same scale. Today comes from the live thing and shows the failure the operator actually hits. Each frame has a tag (state, viewport, unit) and callouts or a caption naming what to notice with its number. A screen too wide for 390px gets a reduced full frame tagged with its true size, then a crop of the changed region at readable scale. Anything rebuilt, sampled or stood in is labelled on the frame.

## Further evidence, only when the decision needs it

Each of these answers a question the operator would otherwise ask. Add one when the card asks that question, in the card's order.

6. **Audit tiles (3–4).** "How big is this?" One measured number per tile with its breakdown underneath and a scope line below: what one unit is, what was excluded.
7. **Full inventory.** "Is that all of them?" Every affected item as bars on one zero-based scale, split into "already fine" and "needs the change", counts at the end of each bar.
8. **What is kept.** "Are we rebuilding something we have?" The existing piece that will be reused, named.
9. **Proposed against live.** "Which of these numbers are real?" The proposed values beside what the live system does today.
10. **Options × criteria table.** "Why this option?" One row per option, one column per criterion the operator cares about, two or three words per cell, the recommended row in the accent. This is the only other place the options appear.
11. **Build shape and rollout.** "How does it land?" At most four nodes named after real components, then at most three one-line steps. The only box-and-arrow part, and it comes after the evidence.

## Close, always

12. **Who decides next, and provenance.** Who acts on the answer and what else it touches, then source, date and commit, and what was not checked.

## Budget

| Card | Sections | Length |
|---|---|---|
| One question | 1–5, 12 | about 1,500px |
| Several questions | 1–5, one of 6–11 per question, 12 | up to 4,000px |

Before rendering, read the sections in order and strike any that restates a finding an earlier one already made. Then cover every frame, chart and table: what is left should be headings, tags and captions, and should not tell the story without them.
