"""Zero-setup, loopback-only interactive --demo mode helpers for Steer."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import desk_d
import steer_config
import focus_state
import system_status

DEMO_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


class DemoTransport:
    """In-memory instant-ack transport used strictly in --demo mode."""

    def deliver(self, owner: str, target_agent: str, prompt: str) -> Tuple[str, str]:
        return ("delivered", "demo-ack")


def validate_demo_host(host: str) -> str:
    """Hard-refuse any non-loopback bind address when --demo unauthenticated mode is active."""
    norm = str(host or "").strip().strip("[]").lower()
    if norm not in DEMO_LOOPBACK_HOSTS:
        raise ValueError(
            f"--demo mode refuses non-loopback host {host!r}; bind strictly to 127.0.0.1, ::1, or localhost"
        )
    return norm


def _demo_chart_svg() -> str:
    return """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="220" viewBox="0 0 360 220">
  <rect width="360" height="220" rx="14" fill="#171A29"/>
  <text x="18" y="30" fill="#EEE8DC" font-family="-apple-system,BlinkMacSystemFont,sans-serif" font-size="14" font-weight="600">Checkout p95 latency (ms)</text>
  <text x="18" y="50" fill="#A3A0BF" font-family="-apple-system,BlinkMacSystemFont,sans-serif" font-size="12">7-day staging benchmark · lower is faster</text>
  <line x1="18" y1="64" x2="342" y2="64" stroke="#2C3248" stroke-width="0.5"/>
  <text x="18" y="88" fill="#CFCAD8" font-family="-apple-system,BlinkMacSystemFont,sans-serif" font-size="12">Edge cache + stale-while-revalidate (A)</text>
  <rect x="18" y="96" width="96" height="16" rx="4" fill="#F2895B"/>
  <text x="122" y="108" fill="#EEE8DC" font-family="ui-monospace,Menlo,monospace" font-size="12">142 ms</text>
  <text x="18" y="138" fill="#CFCAD8" font-family="-apple-system,BlinkMacSystemFont,sans-serif" font-size="12">Origin Redis read-through (B)</text>
  <rect x="18" y="146" width="164" height="16" rx="4" fill="#5D6487"/>
  <text x="190" y="158" fill="#CFCAD8" font-family="ui-monospace,Menlo,monospace" font-size="12">248 ms</text>
  <text x="18" y="188" fill="#CFCAD8" font-family="-apple-system,BlinkMacSystemFont,sans-serif" font-size="12">Current baseline (no cache)</text>
  <rect x="18" y="196" width="268" height="16" rx="4" fill="#3B415C"/>
  <text x="294" y="208" fill="#A3A0BF" font-family="ui-monospace,Menlo,monospace" font-size="12">410 ms</text>
</svg>
"""


# HS322: bundled SKILL.md files the routine inspector reads in --demo (same confined reader as live).
DEMO_SKILLS: Dict[str, str] = {
    "daily-architect-review": """---
name: daily-architect-review
description: Nightly read of yesterday's merged work. Flags risky diffs and drafts one review card.
---

# Daily architect review

Read every pull request merged in the last 24 hours and decide whether anything needs a second look.

## Steps
- Group merged PRs by area: `checkout`, `onboarding`, `settings`
- Flag schema migrations, auth changes and anything touching payments
- Skip dependency bumps unless a major version changed

## Output
- One Steer notice when nothing is risky: "Nothing needs you."
- One Steer ask with A/B options when a diff deserves a rollback or follow-up
""",
    "release-notes-draft": """---
name: release-notes-draft
description: >
  Turns the merged-PR list from the preflight script into customer-facing
  release notes and asks for approval before publishing.
---

# Release notes draft

The preflight `collect_merged_prs.py` writes the merged PR list. If it is empty, stop: no card, 0 tokens.

## Write
- Lead with the one change customers will notice most
- Keep each bullet under 20 words; no internal ticket numbers
- Group as **New**, **Improved**, **Fixed**

## Ask
- Send one Steer ask: A publish now, B edit first, C skip this week
""",
    "weekly-digest": """---
name: weekly-digest
description: Friday summary of shipped work, open decisions and next week's plan.
---

# Weekly digest

Summarize the week for the product workspace in five bullets or fewer, then list open decisions.
""",
    "catch-up": """---
name: catch-up
description: On-demand status rollup triggered from the Catch me up button. Checks live PRs, milestones and alerts, then sends one concise card.
---

# Workspace catch-up

Re-check live state for this workspace since the previous catch-up card and send one rollup card.

## Sources
- Open pull requests, recent merges, and failing CI runs
- Active project milestones, upcoming deadlines, and open alerts
- Latest agent acknowledgments and teammate handoffs

## Rollup shape
- Lead with **On you** (decisions or approvals waiting on you, with a recommended choice)
- Follow with **Shipped / Moving** against plan, then **Next / Watch**
- If nothing needs attention, start the card body with `Nothing needs you.`

## Visual
- Attach one 390px status-rollup visual showing milestone progress or real UI diffs; never render a text list to PNG.
""",
}


def demo_skills_dir(db_path: Path) -> Path:
    """The ephemeral demo sandbox's skills root (next to the demo DB)."""
    return Path(db_path).parent / "skills"


def seed_demo_skills(skills_dir: Path) -> None:
    for slug, text in DEMO_SKILLS.items():
        d = Path(skills_dir) / slug
        d.mkdir(parents=True, exist_ok=True)
        f = d / "SKILL.md"
        f.write_text(text, encoding="utf-8")
        os.chmod(f, 0o600)


def _demo_feed_items(now: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    """Two calm sample reading items for demo Queue-Zero Mix and Clean Reader preview."""
    ref = now or dt.datetime.now(dt.timezone.utc)
    iso = lambda mins: (ref - dt.timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [
        {
            "id": "demo-main-street-walking",
            "kind": "news",
            "title": "How one small town rebuilt its main street around walking",
            "source": "Field Notes",
            "tier": "pinned",
            "url": "https://example.org/articles/main-street-rebuilt",
            "teaser": "Two blocks went car-free after a year of trial weekends. The square is now where people meet.",
            "body_md": (
                "Two blocks went car-free after a year of trial weekends, and shopkeepers who first "
                "opposed the change ended up voting to make it permanent.\n\n"
                "## What changed first\n\n"
                "Instead of starting with a ten-year master plan, the town painted temporary curbs "
                "and moved twenty benches onto the asphalt every Friday afternoon.\n\n"
                "> Once families could cross the street without hurrying, people lingered twice as long.\n\n"
                "## Three practical lessons\n\n"
                "- Measure foot traffic before pouring concrete so debates stay grounded in facts.\n"
                "- Keep delivery alleys open before 10:00 AM so local shops never lose supply access.\n"
                "- Add shade trees and quiet seating before adding signage or events.\n\n"
                "By the second autumn, empty storefronts had filled with a bakery, a hardware co-op, "
                "and a small library annex that stays open into the evening."
            ),
            "published_at": iso(120),
            "read_min": 6,
            "tags": ["urbanism", "design"],
        },
        {
            "id": "demo-quiet-tools-craft",
            "kind": "news",
            "title": "Why quiet tools outlast noisy dashboards",
            "source": "example.org",
            "tier": "discovery",
            "via": "Hacker News",
            "url": "https://example.org/articles/quiet-tools-craft",
            "teaser": "Software that respects attention earns a permanent slot in daily work. Everything else gets muted.",
            "body_md": (
                "Most operational tools start simple and slowly accumulate badges, counters, and "
                "banners until nobody trusts any single number on screen.\n\n"
                "> A quiet tool makes the next decision clear.\n>\n"
                "> Give each paragraph room to breathe, so a quoted thought stays distinct from the commentary.\n\n"
                "## Designing for calm\n\n"
                "A good tool answers one clear question at a glance and stays silent when nothing "
                "needs human judgment.\n\n"
                "- Reserve color for genuine exceptions rather than decoration.\n"
                "- Prefer one clear next action over six competing buttons.\n"
                "- Let people read and decide without leaving their place.\n"
            ),
            "published_at": iso(310),
            "read_min": 4,
            "tags": ["craft", "tools"],
        },
    ]


def seed_demo_workspace(db_path: Path, runtime_assets_dir: Path, balance_deck_file: Path) -> None:
    """Populate an ephemeral demo DB with realistic cards, starter Balance Deck, and Queue-Zero Mix."""
    seed_demo_skills(demo_skills_dir(db_path))
    starter_src = Path(__file__).resolve().parent / "balance-deck.starter.json"
    if starter_src.is_file():
        balance_deck_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(starter_src, balance_deck_file)
        os.chmod(balance_deck_file, 0o600)

    feed_file = Path(db_path).parent / "feed_items.json"
    feed_file.write_text(
        json.dumps({"schema": "feed-items.v1", "items": _demo_feed_items()}, indent=2) + "\n",
        encoding="utf-8",
    )
    os.chmod(feed_file, 0o600)

    media_dir = Path(db_path).parent / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    chart_path = media_dir / "demo-latency-chart.svg"
    chart_path.write_text(_demo_chart_svg(), encoding="utf-8")
    os.chmod(chart_path, 0o600)

    starter_cfg = steer_config.load_steer_config(use_starter_only=True)
    demo_owners = steer_config.owners_table(starter_cfg)
    for k, v in demo_owners.items():
        if k not in desk_d.OWNERS:
            desk_d.OWNERS[k] = v
            desk_d.LETTER_TO_OWNER[v[0]] = k
            for al in v[2]:
                desk_d.PREFIX_TO_OWNER[al] = k

    d = desk_d.DeskDaemon(db_path=db_path, transport=DemoTransport())
    try:
        d.set_queue_zero_mix({"balance": 70, "news": 30, "photos": 0})
        # 1a. A Gemini draft the operator sent for a 2nd opinion (Claude): the edge-cache card below answers it,
        # so that card is at review Stage 1 (Stress-test, defaulting to Codex, the family not yet seen).
        draft = d.create_item(
            owner="product",
            subject="Checkout latency: where should we cache?",
            body="Two cache placements cut checkout p95; pick one for tonight's window.",
            context="- Edge: fastest, more CDN rules\n- Origin Redis: slower, smaller surface",
            kind="question",
            options=[{"key": "A", "label": "Edge cache", "recommended": True}, {"key": "B", "label": "Origin Redis"}],
            target_agent="product-proj-checkout",
            provider="gemini", model="gemini-4-neon-high",
        )
        _demo_answer(d, draft["code"], "steer: 2nd opinion (Claude)", intent="second_opinion", target="claude",
                     created_min=52, resolved_min=47)
        # 1. 1-tap A/B/C decision card with a crisp 390px visual chart
        edge = d.create_item(
            owner="product",
            subject="Checkout latency: ship edge cache tonight?",
            body="Staging benchmarks cut p95 checkout latency from 410 ms to 142 ms with zero cache-key leaks across tenants.",
            context=(
                "## Risk\n- Undo: easy\n- Blast: public\n- Prod: live\n- Deps: few\n\n"
                "## Benchmark summary\n"
                "- Edge cache (Option A): 142 ms p95, instant purge on price edit\n"
                "- Origin Redis (Option B): 248 ms p95, zero CDN rule changes\n"
                "- Rollback: single feature flag flip in under 10 seconds"
            ),
            kind="question",
            options=[
                {"key": "A", "label": "Ship edge cache to 25% canary tonight", "detail": "Best p95 (142 ms) with auto-rollback", "recommended": True},
                {"key": "B", "label": "Ship origin Redis read-through first", "detail": "248 ms p95, smaller surface area"},
                {"key": "C", "label": "Hold until Monday morning"},
            ],
            media_paths=[str(chart_path)],
            topic_key="checkout:edge-cache",
            target_agent="product-proj-checkout",
            parent_code=draft["code"],
            provider="claude", model="claude-opus-5-5", effort="high",
        )
        d.conn.execute("UPDATE items SET created_at = ? WHERE code = ?", (_ago(31), edge["code"]))
        d.conn.commit()
        # 1b. Routine-spawned decision card (quiet Playbook provenance in the meta row)
        rel_card = d.create_item(
            owner="ops",
            subject="Publish v0.5.4 release notes to changelog?",
            body="Merged 4 fixes since yesterday's tag with zero breaking changes. Draft changelog is ready for sign-off.",
            context=(
                "## Risk\n- Undo: easy\n- Blast: team\n- Prod: no\n- Deps: none\n\n"
                "- Included PRs: #410, #411, #412, #415\n- Verification: all CI suites green, docs updated"
            ),
            kind="question",
            # Multi-letter keys (up to 8 chars are valid) so the 390 gate and catalog catch keycap regressions.
            options=[
                {"key": "SHIP", "label": "Publish draft release notes", "recommended": True},
                {"key": "EDIT", "label": "Tighten the wording first", "detail": "Agent redrafts, then asks again"},
                {"key": "HOLD", "label": "Hold until Friday's cut"},
            ],
            topic_key="ops:release-notes-draft",
            target_agent="ops-orchestrator",
            provider="claude", model="claude-opus-5-5",
            routine_id="release-notes",
        )
        d.conn.execute("UPDATE items SET created_at = ? WHERE code = ?", (_ago(14), rel_card["code"]))
        d.conn.commit()
        # 2. Living Alert card with breakdown history
        al = d.upsert_alert_item(
            owner="ops",
            alert_key="demo:webhook-502",
            subject="Elevated 502 rate on /api/webhooks",
            body="Upstream billing webhook handler saw 14 transient 502s over 10 minutes; retries succeeded with zero dropped events.",
            context="- Affected route: POST /api/webhooks/billing\n- Customer impact: 0 failed charges (auto-retry recovered)",
            urgency="urgent",
            target_agent="ops-orchestrator",
            alert_meta={
                "alert_key": "demo:webhook-502",
                "severity": "urgent",
                "short_id": "OPS-WEB-42",
                "events": 14,
                "users": 3,
                "owner_role": "ops-orchestrator",
                "owner_label": "Ops Orchestrator",
                "source": "sentry",
                # Woken for the issue before the card opened: the timeline must still read in time order.
                "woke_at": _ago(15),
                "wake_status": "woken",
            },
        )
        d.merge_alert_breakdown(
            owner="ops",
            parent_code=al["code"],
            subject="Root cause isolated — PR #412 ready",
            body="Keep-alive timeout mismatch (60s proxy vs 55s worker). Fix PR #412 bumps worker keep-alive to 65s.",
            context="- Fix PR: https://github.com/example/app/pull/412\n- Status: CI green, waiting for deploy window",
            links=[{"label": "PR #412", "url": "https://github.com/example/app/pull/412", "kind": "pr"}],
            sender="ops-orchestrator",
        )
        # 3. Rich-context threaded card with > quote callouts
        parent = d.create_item(
            owner="product",
            subject="Design review check-in",
            body="Design team shared two layout updates and asked for our call on the onboarding copy.",
            context="- Status: Ready for final tone sign-off",
            kind="notice",
            target_agent="product-orchestrator",
            provider="claude", model="claude-opus-5-5",
        )
        _demo_answer(d, parent["code"], "steer: Ask design for the 6-word headline variant", intent="steer",
                     created_min=40, resolved_min=36)
        teammate = d.create_item(
            owner="product",
            subject="Approve teammate replies + sprint split",
            body="Two teammates are waiting on a quick answer. Pick our sprint split and confirm both draft replies below.",
            context=(
                "## Draft replies\n"
                "- Onboarding copy (PR #408): Approve shorter headline\n"
                "> Love the shorter 6-word hero headline. Ship #408 as-is and defer the secondary animation to next week.\n"
                "\n"
                "- Billing export (ENG-214): Keep CSV async\n"
                "> Keep exports async with email notice for v1 so checkout stays fast.\n"
                ">\n"
                "> We can add instant preview for small accounts in Phase 2.\n"
                "\n"
                "## Sprint split\n"
                "- Track 1: Edge cache canary + observability\n"
                "- Track 2: Settings mobile polish"
            ),
            kind="question",
            parent_code=parent["code"],
            options=[
                {"key": "A", "label": "Post both replies + run Track 1 & 2 in parallel", "recommended": True},
                {"key": "B", "label": "Post both replies + focus 100% on Track 1 first"},
            ],
            target_agent="product-orchestrator",
            provider="codex", model="gpt-6-sol", effort="xhigh",
        )
        d.conn.execute("UPDATE items SET created_at = ? WHERE code = ?", (_ago(22), teammate["code"]))
        d.conn.commit()
        # 4. Slim 1-tap FYI notice
        d.create_item(
            owner="personal",
            subject="Weekend cabin checklist synced",
            body="Packed list, offline map pins, and dinner plan are saved for Friday departure.",
            context="- Departure: Friday 4:30 PM\n- Weather: Clear, 62°F high / 41°F low",
            kind="notice",
            target_agent="personal-orchestrator",
        )
        # 5. Device-neutral Action card (4th core primitive)
        d.create_item(
            owner="product",
            subject="Create API token for issue tracker",
            body="Create an internal integration token with issue and release scopes so agents can inspect and resolve issues directly.",
            context=(
                "## Scopes\n"
                "```copy\n"
                "Issue & Event: Read & Write · Project: Read & Write · Release: Admin · Org: Read\n"
                "```"
            ),
            kind="action",
            action_meta={
                "unblocks": "Lets agents inspect, triage, and close issue-tracker alerts natively via MCP.",
                "hint": "~60s",
                "steps": [
                    "Open Custom Integrations settings in your issue tracker",
                    "Create an internal integration with the scopes below",
                    "Store the token in your secret manager and wire it into MCP",
                ],
            },
            links=[{"label": "Open settings", "url": "https://example.com/settings/integrations", "kind": "link"}],
            topic_key="ops:tracker-mcp-token",
            target_agent="product-orchestrator",
        )
        # 6. Activity > Working: a short agent reply, a long one, and a quiet "No update yet" row.
        _seed_demo_waiting(d, owner="product", target_agent="product-proj-checkout", minutes_ago=6,
                           subject="Checkout cache rollout plan",
                           reply="steer: Option A, and keep the purge hook behind the flag",
                           ack=("Canary at 25%: zero cache-key leaks, p95 steady at 141 ms. "
                                "Promoting to 100% at 21:30 unless you say hold.", 2), provider="codex", model="gpt-6-sol")
        _seed_demo_waiting(d, owner="product", target_agent="product-orchestrator", minutes_ago=18,
                           subject="Onboarding copy: final tone pass",
                           reply="steer: Ship the shorter headline and cut the second paragraph",
                           ack=("Tone pass on all 4 onboarding screens: 6-word hero in, second paragraph cut. "
                                "Rechecking empty states, then opening the PR.", 9), provider="claude", model="claude-opus-5-5",
                           effort="high")
        _seed_demo_waiting(d, owner="ops", target_agent="ops-orchestrator", minutes_ago=14,
                           subject="Webhook keep-alive fix",
                           reply="steer: Deploy PR #412 in tonight's window")
        # A wait with a due time (Working's Waiting card) and one past its time (back in Ops, marked Late).
        _seed_demo_waiting(d, owner="ops", target_agent="ops-orchestrator", minutes_ago=3 * 60,
                           subject="Vendor contract countersign", reply="steer: Chase legal for the signed copy",
                           ack=("Legal has the contract. Checking back tomorrow morning once they countersign.", 40),
                           until_minutes=18 * 60)
        _seed_demo_waiting(d, owner="product", target_agent="product-orchestrator", minutes_ago=7 * 60,
                           subject="Pricing page test readout", reply="A: Run it to 2,000 visits",
                           ack=("Readout by 2pm once the test passes 2,000 visits.", 5 * 60),
                           until_minutes=-95, decision_id="demo-owed-2")
        # Owed list: an option tap from two days ago that no agent has closed yet, and one message the
        # router could not place (the server cards it as "Which workspace is this for?" at start).
        _seed_demo_waiting(d, owner="ops", target_agent="ops-orchestrator", minutes_ago=2 * 24 * 60 + 95,
                           subject="Rotate the staging deploy key", reply="A: Rotate now and update CI",
                           decision_id="demo-owed-1")
        d.conn.execute(
            "INSERT INTO inbound(rowid, sender, text, received_at, status, route_method, route_json, routed_at) "
            "SELECT MIN(0, COALESCE(MIN(rowid), 0)) - 1, ?, ?, ?, 'needs_clarify', 'clarify', ?, ? FROM inbound",
            (desk_d.DEFAULT_PWA_SENDER, "When does the launch email go out to the next two waves?",
             _ago(40), '[{"action": "clarify"}]', _ago(40)),
        )
        d.conn.commit()
        _seed_demo_history(d)
        # D279: a week of Balance Deck votes (8 up, 2 hidden) so Steer presets shows a live
        # "10 votes this week, 2 hidden" curator line; the presets keep their shipped defaults.
        for n in range(1, 9):
            d.record_balance_vote(card_id=f"starter-{n:02d}", vote="up")
        for n in (11, 12):
            d.record_balance_vote(card_id=f"starter-{n:02d}", vote="down", reason="Too generic")
        # Live > Teams priority lines at every age the list draws: fresh (2 days), dimmed with "Keep this week"
        # (9 days), and Personal with none, so "Add priority" shows too.
        now = desk_d.utc_now()
        d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('team_priorities', ?)", (json.dumps({
            "product": {"text": "Get Checkout V2 into public beta", "set_at": desk_d.iso_utc(now - dt.timedelta(days=2))},
            "ops": {"text": "Resume every role after a reboot", "set_at": desk_d.iso_utc(now - dt.timedelta(days=9))},
        }),))
        d.conn.commit()
    finally:
        d.close()


def _seed_demo_history(d: Any) -> None:
    """Activity > History: archived multi-turn threads across System and business workspaces (chose / done /
    no update / note / read), spread over today, this week and earlier so every window has rows."""
    def turn(owner, subject, body, *, reply, created, resolved, kind="question", parent=None, options=None, ack=None,
             proof=""):
        item = d.create_item(owner=owner, subject=subject, body=body, kind=kind, target_agent=f"{owner}-orchestrator",
                             parent_code=parent, options=options)
        d.conn.execute("UPDATE items SET status = ?, reply_text = ?, created_at = ?, resolved_at = ? WHERE code = ?",
                       ("delivered" if reply else "answered", reply, _ago(created), _ago(resolved), item["code"]))
        d.conn.commit()
        if ack:
            # ``proof`` is `steer done <CODE> --proof`: it is what Live > Teams lists under Shipped today. Proof
            # closes only owed work, so the agent picks the card up first, exactly as a real one does.
            if proof:
                d.ack_item(owner=owner, code=item["code"], status_text="Picked up.", sender=f"{owner}-orchestrator")
            d.ack_item(owner=owner, code=item["code"], status_text=ack, sender=f"{owner}-orchestrator", proof=proof)
            key, stamp = f"waiting_ack:{item['code']}", _ago(resolved - 1)
            rec = json.loads(d.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()[0])
            rec.update({k: stamp for k in ("at", "closed_at") if k in rec})
            rec["history"] = [dict(h, at=stamp) for h in rec["history"]]
            d.conn.execute("UPDATE meta SET value = ? WHERE key = ?", (json.dumps(rec), key))
        # Settled history, never Working: closed the way a fold or a Hide closes a Working row.
        d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (f"dismissed_waiting:{item['code']}", "1"))
        d.conn.commit()
        return item["code"]

    ab = [{"key": "A", "label": "Prune images and add a weekly prune routine"}, {"key": "B", "label": "Grow the volume by 50 GB"}]
    disk = turn("ops", "Build box disk at 86%", "Docker layers grew 41 GB this week.", reply="steer: what is using it?",
                created=190, resolved=185)
    disk = turn("ops", "Disk: 41 GB of stale images", "Stale build images are the bulk of it.", reply="A: " + ab[0]["label"],
                created=150, resolved=140, parent=disk, options=ab)
    turn("ops", "Weekly prune routine is live", "First run Sunday 03:00.", reply="Acknowledged", kind="notice",
         created=12, resolved=9, parent=disk, ack="Pruned 41 GB; disk at 52%. Weekly prune runs Sun 03:00.")
    turn("ops", "Nightly backup verify skipped one volume", "The media volume was locked during verify.",
         reply="A: Re-run the verify with a checksum pass", created=95, resolved=90,
         options=[{"key": "A", "label": "Re-run the verify with a checksum pass"}, {"key": "B", "label": "Skip until tomorrow"}],
         ack="Re-run passed: 3 of 3 volumes verified.", proof="Verify re-run green on all 3 volumes; report in the backup log")
    price = turn("product", "Pricing page: which headline?", "Two headline variants tested at parity.",
                 reply="steer: show me both on mobile", created=70, resolved=66)
    turn("product", "Pricing page headline, mobile mockups", "Both variants at 390px are attached.",
         reply="B: Outcome-first headline", created=40, resolved=6, parent=price,
         options=[{"key": "A", "label": "Feature-first headline"}, {"key": "B", "label": "Outcome-first headline"}])
    turn("product", "Sunset the legacy CSV export?", "Two accounts still call it weekly.",
         reply="steer: check with the two accounts still using it before we turn it off", created=140, resolved=130)
    turn("product", "Release 0.9 shipped to staging", "All checks green.", reply="Done", created=300, resolved=290,
         ack="Promoted to production at 14:05, error rate flat.", proof="Release 0.9 live in production; error rate flat for 4 h")
    turn("personal", "Car registration renews in 30 days", "Renewal opens online next week.", reply="Acknowledged",
         kind="notice", created=60, resolved=58)
    turn("personal", "Thought dump", "Book the dentist for early next month and move the gym slot to mornings.",
         reply=None, kind="dump", created=35, resolved=35)
    turn("product", "Q3 roadmap: cut the reporting revamp?", "Reporting revamp slips two sprints if kept.",
         reply="A: Cut it from Q3", created=60 * 52, resolved=60 * 51,
         options=[{"key": "A", "label": "Cut it from Q3"}, {"key": "B", "label": "Keep it, slip onboarding"}],
         ack="Roadmap updated; reporting moved to Q4.")
    turn("ops", "Rotate the staging deploy key?", "The key is 340 days old.", reply="Yes", created=60 * 24 * 9,
         resolved=60 * 24 * 9 - 20, ack="Rotated; staging deploys verified.")
    turn("personal", "Weekend plan synced", "Cabin list and map pins saved.", reply="Acknowledged", kind="notice",
         created=60 * 24 * 12, resolved=60 * 24 * 12 - 5)


def _ago(minutes: int) -> str:
    return desk_d.iso_utc(desk_d.utc_now() - dt.timedelta(minutes=minutes))


def _demo_answer(d: Any, code: str, reply: str, *, intent: str, target: str = "", created_min: int, resolved_min: int) -> None:
    """Mark a demo card answered and delivered with a stored intent, as a real tap would leave it."""
    d.conn.execute(
        "UPDATE items SET status = 'delivered', reply_text = ?, decision_intent = ?, target_provider = ?, "
        "created_at = ?, resolved_at = ? WHERE code = ?",
        (reply, intent, target, _ago(created_min), _ago(resolved_min), code),
    )
    d.conn.commit()


def _seed_demo_waiting(d: Any, *, owner: str, target_agent: str, minutes_ago: int, subject: str, reply: str,
                       ack: Any = None, provider: str = "", model: str = "", effort: str = "",
                       decision_id: Any = None, until_minutes: Any = None) -> None:
    """A card already answered and delivered to its agent, optionally with the agent's latest status ack.

    ``decision_id`` marks an option tap: it stays in Working until an agent closes it. ``until_minutes`` gives the
    ack a `--until` that far from now (negative: already late)."""
    item = d.create_item(owner=owner, subject=subject, body=subject, kind="question", target_agent=target_agent)
    now = desk_d.utc_now()
    sent_at = desk_d.iso_utc(now - dt.timedelta(minutes=minutes_ago))
    d.conn.execute("UPDATE items SET status = 'delivered', reply_text = ?, resolved_at = ?, decision_id = ? WHERE code = ?",
                   (reply, sent_at, decision_id, item["code"]))
    d.conn.execute(
        "INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at, delivered_at, decision_id) "
        "SELECT id, owner, target_agent, ?, 'delivered', ?, ?, ? FROM items WHERE code = ?",
        (reply, sent_at, sent_at, decision_id, item["code"]),
    )
    if decision_id:
        d.conn.execute("UPDATE meta SET value = MIN(value, ?) WHERE key = ?", (sent_at, desk_d.OWED_SINCE_META_KEY))
    d.conn.commit()
    if ack:
        d.ack_item(owner=owner, code=item["code"], status_text=ack[0], sender=target_agent, provider=provider, model=model,
                   effort=effort, until=desk_d.iso_utc(now + dt.timedelta(hours=1)) if until_minutes is not None else "")
        at = desk_d.iso_utc(now - dt.timedelta(minutes=ack[1]))
        until = desk_d.iso_utc(now + dt.timedelta(minutes=until_minutes or 0))
        d.conn.execute(
            "UPDATE meta SET value = json_set(value, '$.at', ?, '$.history[0].at', ?) WHERE key = ?",
            (at, at, f"waiting_ack:{item['code']}"),
        )
        if until_minutes is not None:
            d.conn.execute("UPDATE meta SET value = json_set(value, '$.until', ?) WHERE key = ?",
                           (until, f"waiting_ack:{item['code']}"))
        d.conn.commit()


def _demo_routine(rid: str, owner: str, mode: str, schedule: str, tz: str, skill: str, *, status: str,
                  now_dt: Any, next_in: Any = None, last_ago: Any = None, enabled: bool = True,
                  preflight: bool = False, script_name: str = "", template: str = "", on_change: bool = False,
                  max_minutes: Any = None, trigger: str = "schedule", trigger_label: str = "",
                  title: str = "") -> Dict[str, Any]:
    """One routine row in the exact collect_routines() shape."""
    base = desk_d.utc_now(now_dt)
    return {
        "id": rid, "owner": owner, "mode": mode, "schedule": "" if trigger == "on-demand" else schedule,
        "timezone": tz, "skill": skill, "enabled": enabled, "expires": None, "status": status,
        "next_run_at": None if trigger == "on-demand" else (desk_d.iso_utc(base + next_in) if next_in is not None else None),
        "last_run_at": desk_d.iso_utc(base - last_ago) if last_ago is not None else None,
        "kind": "watch" if mode == "watch" else ("cli_skill" if preflight else "skill"),
        "has_preflight": preflight, "script_name": script_name, "template": template,
        "on_change": on_change, "max_minutes": max_minutes,
        "trigger": trigger, "trigger_label": trigger_label, "title": title,
        "source": "config", "summary": "", "snapshot_stale": False,
    }


def demo_projects_feed(now_dt: dt.datetime) -> Dict[str, Any]:
    """Invented project rows, as a workspace's own collector would publish them with `steer focus projects`."""
    as_of = desk_d.iso_utc(desk_d.utc_now(now_dt) - dt.timedelta(minutes=12))
    today = desk_d.utc_now(now_dt).date()
    day = lambda n: (today + dt.timedelta(days=n)).isoformat()
    return focus_state.validate_projects_feed({
        "schema": focus_state.PROJECTS_SCHEMA, "source": "tracker collector", "as_of": as_of, "projects": [
            {"id": "checkout-v2", "name": "Checkout V2", "link": "https://tracker.example.com/project/checkout-v2",
             "today": {"merged": 3, "proven": 1}, "next": {"name": "Public beta", "date": day(7), "percent": 64},
             "blockers": [{"id": "PRD-131", "title": "Tax service sandbox keys", "owner": "Finance", "state": "Todo",
                           "link": "https://tracker.example.com/issue/PRD-131"}],
             "tickets": ["PRD-118", "PRD-124"]},
            {"id": "billing", "name": "Billing", "link": "https://tracker.example.com/project/billing",
             "today": {"merged": 0, "proven": 2}, "next": {"name": "Invoice export", "date": day(-1), "percent": 88}, "blockers": [],
             "tickets": ["PRD-140"]},
            {"id": "onboarding", "name": "Onboarding", "unknown": ["today"],
             "next": {"name": "Copy refresh", "date": day(14), "percent": 20}},
        ]}, now=desk_d.utc_now(now_dt))


def build_demo_system_status(config: Dict[str, Any], now_fn: Callable[[], Any],
                             db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return realistic simulated System telemetry for --demo mode.

    With ``db_path`` the team focus lists are derived from the demo desk's owed list, as on a live desk."""
    now_dt = now_fn()
    now_iso = desk_d.iso_utc(now_dt)
    now_ts = desk_d.utc_now(now_dt).timestamp()
    snap = {
        "collected_at": now_iso,
        "system_owner": config.get("system_owner"),
        "boxes": {
            "schema_version": 1,
            "probed_at": now_iso,
            "boxes": [
                {"name": "backup-nas", "status": "online", "role": "Backups",
                 "disk_pct": 61, "disk_free_gb": 840},
                {"name": "work-laptop", "status": "sleeping", "expected_offline": True,
                 "role": "Portable workspace"},
                {"name": "edge-relay", "status": "online", "role": "Relay",
                 "upgradable_count": 5, "security_upgradable_count": 2},
                {"name": "local-host", "is_local": True, "status": "online",
                 "upgradable_count": 3, "security_upgradable_count": 0,
                 "reboot_required": False, "failed_units": 0},
            ],
        },
        "level": "ok",
        "alerts": [],
        "alert_levels": [],
        "alert_scopes": [],
        "level_fleet": "ok",
        "level_machine": "ok",
        "machine": {
            "host": config.get("host_label") or "Steer Host",
            "label": config.get("host_label") or "Steer Host",
            "cores": 12,
            "uptime_days": 14,
            "load": [0.42, 0.38, 0.31],
            "ram": {"used_gb": 11.4, "total_gb": 32.0, "avail_gb": 20.6, "used_pct": 35.6},
            "swap": {"used_gb": 0.1, "total_gb": 8.0, "used_pct": 1.2, "cold": True},
            "psi": {"level": "ok", "some_avg60": 0.0, "full_avg60": 0.0},
            "psi_io": {"some_avg10": 0.4, "some_avg60": 0.3, "full_avg10": 0.1, "full_avg60": 0.1},
            "disks": [{"mount": "/", "used_pct": 41.0, "used_gb": 205.0, "total_gb": 500.0, "free_gb": 295.0}],
        },
        "pools": [
            {"name": "Primary Model Pool", "pct": 24, "reset": "4h 12m", "stale": False, "state": "ok"},
            {"name": "Secondary Pool", "pct": 11, "reset": "2d 8h", "stale": False, "state": "ok"},
            # HS262: Codex with two banked reset credits -> a 3-tank segmented capacity tile.
            {"id": "codex", "provider": "openai", "label": "Codex", "used_pct": 76.0, "stale": False, "age_sec": 240,
             "window_end": desk_d.iso_utc(desk_d.utc_now(now_dt) + dt.timedelta(hours=63, minutes=10)),
             **system_status.codex_credit_fields(76.0, {"available_count": 2, "credits": [
                 {"status": "available", "granted_at": desk_d.iso_utc(desk_d.utc_now(now_dt) - dt.timedelta(days=9)),
                  "expires_at": desk_d.iso_utc(desk_d.utc_now(now_dt) + dt.timedelta(days=5, hours=6))},
                 {"status": "available", "granted_at": desk_d.iso_utc(desk_d.utc_now(now_dt) - dt.timedelta(days=2)),
                  "expires_at": desk_d.iso_utc(desk_d.utc_now(now_dt) + dt.timedelta(days=18, hours=14))},
                 {"status": "used", "granted_at": desk_d.iso_utc(desk_d.utc_now(now_dt) - dt.timedelta(days=20)),
                  "expires_at": desk_d.iso_utc(desk_d.utc_now(now_dt) + dt.timedelta(days=1))},
             ]}, now=now_ts)},
        ],
        "fleet": [
            {"owner": "product", "team_label": "Product", "name": "product-orchestrator", "display_label": "Orchestrator", "role_kind": "orchestrator", "state": "waiting"},
            {"owner": "product", "team_label": "Product", "name": "product-lane-webhook", "display_label": "Webhook retry guard",
             "role_kind": "task", "state": "working", "app": "antigravity", "model": "gemini-4-neon-high", "working_started_at": now_ts - 14 * 60,
             "ticket_meta": {"ticket": "PRD-118"}},
            {"owner": "product", "team_label": "Product", "name": "product-lane-empty-state", "display_label": "Checkout empty state",
             "role_kind": "task", "state": "working", "app": "antigravity", "model": "claude-opus-5-6", "effort": "high", "state_since_ts": now_ts - 6 * 60},
            # HS202 (D184): idle roles carry state_since_ts so --demo shows every recency tier.
            {"owner": "product", "team_label": "Product", "name": "product-proj-checkout", "app": "claude", "display_label": "Checkout PM", "role_kind": "project", "state": "idle", "state_since_ts": now_ts - 3 * 3600},
            {"owner": "product", "team_label": "Product", "name": "product-proj-onboarding", "app": "codex", "model": "gpt-6-sol", "effort": "xhigh", "display_label": "Onboarding PM", "role_kind": "project", "state": "done", "state_since_ts": now_ts - 18 * 60},
            {"owner": "product", "team_label": "Product", "name": "product-design", "app": "antigravity", "display_label": "Design", "role_kind": "standing", "state": "idle", "state_since_ts": now_ts - 26 * 3600},
            {"owner": "product", "team_label": "Product", "name": "product-research", "app": "claude", "display_label": "Research", "role_kind": "standing", "state": "idle", "state_since_ts": now_ts - 4 * 86400},
            {"owner": "ops", "team_label": "Ops", "name": "ops-orchestrator", "display_label": "Orchestrator", "role_kind": "orchestrator", "state": "waiting"},
            {"owner": "ops", "team_label": "Ops", "name": "ops-release", "app": "codex", "display_label": "Release", "role_kind": "standing", "state": "done", "state_since_ts": now_ts - 50 * 60},
            {"owner": "ops", "team_label": "Ops", "name": "ops-docs", "app": "claude", "display_label": "Docs", "role_kind": "standing", "state": "idle"},
            # D248: an hc Claude Code lane holding a ticket (Live Roles card + provider marks).
            {"owner": "ops", "team_label": "Ops", "name": "ops-lane-cache", "app": "claude-code", "display_label": "Cache lane", "role_kind": "task", "state": "blocked",
             "ticket_meta": {"ticket": "OPS-42", "status": "In Progress"}},
            {"owner": "personal", "team_label": "Personal", "name": "personal-orchestrator", "display_label": "Orchestrator", "role_kind": "orchestrator", "state": "idle"},
        ],
        # Every configured workspace has a Pulse row. `fleet_status` is the state under the open cards; the desk's
        # own open Decision and Action cards decide "waiting on you" below, as on a live desk.
        "pulse": [
            {"owner": "product", "state": "moving", "fleet_status": "working", "active_count": 2, "roster_count": 7,
             "seen_ts": now_ts, "outcome_line": "Waiting on checkout cache decision"},
            {"owner": "ops", "state": "stalled", "fleet_status": "stalled", "active_count": 0, "roster_count": 4,
             "seen_ts": now_ts, "blocked_count": 1, "outcome_line": "PR #412 ready for deploy window"},
            {"owner": "personal", "state": "caught_up", "fleet_status": "quiet", "active_count": 0, "roster_count": 1,
             "seen_ts": now_ts, "queue_ready": 0, "resolved_today": 3},
        ],
        "steer_counts": {"product": 1, "ops": 0, "personal": 0},
        "focus": {
            "product": {
                "headline": "Checkout V2 launch",
                "jobs_cap": 3,
                "queued": [
                    {"title": "Billing preview"},
                    {"title": "Email copy pass"},
                    {"title": "Mobile QA"},
                    {"title": "Launch checklist"},
                ],
                "shipped": [
                    {"title": "Cache key purge hook", "age": "18m ago"},
                    {"title": "Pricing banner", "age": "2h ago"},
                    {"title": "Cart tax rounding", "age": "4h ago"},
                ],
                "updated_at": now_iso,
            },
            "ops": {
                "headline": "Release pipeline refresh",
                "jobs_cap": 2,
                "stall_reason": "quota or paused, nothing running",
                "running": [],
                "queued": [
                    {"title": "Canary deploy gate"},
                    {"title": "Changelog diff check"},
                    {"title": "Rollback drill"},
                ],
                "shipped": [],
                "updated_at": now_iso,
            },
            "personal": {
                "headline": "Weekend trip prep",
                "running": [],
                "queued": [],
                "shipped": [],
                # Set by hand three hours ago and not touched since: shown dimmed with its age.
                "updated_at": desk_d.iso_utc(desk_d.utc_now(now_dt) - dt.timedelta(hours=3)),
            },
        },
        "queue": {"queued": 0, "held": 0, "push_uncertain": 0},
        "incident_watch": {"status": "ok", "active_alerts": []},
        # HS231/HS322: read-only routines across two workspaces: a CLI-preflight skill, a plain skill,
        # a 0-token watch, and one paused skill (the inspector reads demo SKILL.md files).
        "routines": [
            _demo_routine("catch-up", "product", "routine", "", "America/Los_Angeles", "catch-up",
                          status="on-demand", last_ago=dt.timedelta(hours=3), template="claude-writer",
                          max_minutes=15, trigger="on-demand", trigger_label="Catch me up button",
                          title="Summarize live status and blockers", now_dt=now_dt),
            _demo_routine("nightly-review", "product", "routine", "0 0 * * *", "UTC", "daily-architect-review",
                          status="scheduled", next_in=dt.timedelta(hours=12), last_ago=dt.timedelta(hours=12),
                          template="claude-review", max_minutes=25,
                          title="Review yesterday's merged pull requests", now_dt=now_dt),
            _demo_routine("catch-up", "ops", "routine", "", "America/Los_Angeles", "catch-up",
                          status="on-demand", last_ago=dt.timedelta(hours=2), template="claude-writer",
                          max_minutes=15, trigger="on-demand", trigger_label="Catch me up button",
                          title="Summarize fleet health and open work", now_dt=now_dt),
            _demo_routine("release-notes", "ops", "routine", "0 17 * * 1-5", "America/Los_Angeles",
                          "release-notes-draft", status="done", next_in=dt.timedelta(hours=5, minutes=25),
                          last_ago=dt.timedelta(hours=18, minutes=35), preflight=True,
                          script_name="collect_merged_prs.py", template="claude-writer", max_minutes=15,
                          title="Draft release notes from merged PRs", now_dt=now_dt),
            _demo_routine("release-watch", "ops", "watch", "*/30 * * * *", "UTC", "", status="quiet",
                          next_in=dt.timedelta(minutes=18), last_ago=dt.timedelta(minutes=12),
                          script_name="release_watch.sh", on_change=True,
                          title="Watch release repo for new tags", now_dt=now_dt),
            _demo_routine("weekly-digest", "product", "routine", "0 16 * * 5", "America/Los_Angeles", "weekly-digest",
                          status="disabled", enabled=False,
                          title="Recap shipped work and open decisions", now_dt=now_dt),
            # HS431: a playbook another account exports as a read-only snapshot (no SKILL.md crosses UIDs).
            {**_demo_routine("inbox-sweep", "personal", "routine", "0 7 * * *", "America/Los_Angeles", "inbox-sweep",
                             status="done", next_in=dt.timedelta(hours=9), last_ago=dt.timedelta(hours=15),
                             preflight=True, script_name="inbox_preflight.py",
                             title="Sweep the inbox for replies that need you", now_dt=now_dt),
             "source": "snapshot",
             "summary": "Reads overnight mail, drafts replies for threads waiting on you, and sends one card."},
        ],
    }
    snap["focus"] = system_status.project_live_focus(snap["fleet"], snap["focus"], snap["focus"].keys(), now=now_ts,
                                                     owed=system_status.derive_owed_focus(db_path, now=now_ts),
                                                     projects={"product": demo_projects_feed(now_dt)})
    cards = system_status._pulse_cards(db_path, now_ts, tuple(row["owner"] for row in snap["pulse"]))
    priorities = system_status.load_team_priorities(db_path)
    snap["pulse"] = [system_status.with_team_priority(system_status.with_team_waiting(row, cards, now_ts), priorities, now_ts)
                     for row in snap["pulse"]]
    return snap


def run_demo_cli(run_server_fn: Callable[..., Any], host: str, port: int, banner: str = "") -> int:
    """Validate loopback host, seed an ephemeral workspace, and serve --demo."""
    try:
        validate_demo_host(host)
    except ValueError as exc:
        raise SystemExit(f"desk-deck: {exc}") from None
    with tempfile.TemporaryDirectory(prefix="steer-demo-") as demo_tmp:
        demo_root = Path(demo_tmp).resolve()
        db_path = demo_root / "demo.db"
        seed_demo_workspace(db_path, demo_root / "assets", demo_root / "balance-deck" / "deck.json")
        demo_cfg = steer_config.load_steer_config(use_starter_only=True)
        srv = run_server_fn(
            host=host,
            port=port,
            db_path=db_path,
            banner=banner,
            demo_mode=True,
            config=demo_cfg,
        )
        try:
            print(f"Steer demo ready -> http://{host}:{port} (loopback-only, ephemeral sandbox)", flush=True)
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            try:
                srv.server_close()
            finally:
                if not getattr(srv.deck_app, "_closed", False):
                    srv.deck_app.close()
    return 0
