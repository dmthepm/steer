#!/usr/bin/env python3
"""D422 round 6 (Security HOLD on 2614033): the exact live owner at every door that was still open.

1. The gate's envelope authorises focus set/clear, fold, ack and an alert update, so its owner is exact too.
2. Text and files queued before a workspace was retired are stopped before any sender is called.
3. A retired workspace's card is read-only: park, snooze, unsnooze, undo and dismiss are refused in the transaction.
4. A structured owner is an id. Aliases are for typed text; false / 0 / [] / {} are refused, never an omission.
Also: `steer show --owner` reaches the server, so a shared code opens that workspace's card.

Each test fails on 2614033.

Security's review of the first cut (18926bf) added four, each failing there:
a. Dump Undo checks every member's workspace before it deletes anything (RetiredDumpUndoTests).
b. A supplied owner is kept as supplied, blanks included; only omission means every workspace (SuppliedOwnerTests).
c. Herdr Jump: an exact id beats any alias or label, in either roster order (herdr/steer/tests, 6d).
d. Dismiss takes a card code only and spells both keys from the row it found (DismissKeyTests).

The second review (83a2aaf) added three, each failing there:
e. --owner / --business are one selector, given once; a second occurrence is a parse error (SuppliedOwnerTests).
f. `constructor` and `prototype` are workspace ids like any other for Herdr Jump (herdr/steer/tests, 6e).
g. A terminal whose supplied space id cannot be verified is left out of Jump (herdr/steer/tests, 6f).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import deck_attachments  # noqa: E402
import deck_pwa  # noqa: E402
import deck_views  # noqa: E402
import desk_d  # noqa: E402
import focus_state  # noqa: E402
import inbox_sync  # noqa: E402
import steer_cli  # noqa: E402
import test_history_ledger as ledger  # noqa: E402

ago = ledger.ago


@contextlib.contextmanager
def retired(owner: str):
    """Today's config without `owner`: what a restart after removing a workspace leaves behind."""
    with mock.patch.dict(desk_d.OWNERS):
        del desk_d.OWNERS[owner]
        yield


class Recorder:
    """A transport and a file sender that only record who they were asked to reach."""

    def __init__(self) -> None:
        self.calls = []

    def deliver(self, owner, target_agent, prompt_text):
        self.calls.append((owner, target_agent))
        return "delivered", "ok"

    def send_files(self, owner, target_agent, files):
        self.calls.append((owner, target_agent, [f["name"] for f in files]))
        return {"ok": True, "stored": True, "notified": True}


def run_cli(argv, **kwargs):
    """steer_cli.main(argv) -> (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = steer_cli.main(argv, **kwargs)
        except SystemExit as exc:
            rc = int(exc.code) if isinstance(exc.code, int) else 2
    return rc, out.getvalue(), err.getvalue()


def remote_flags(test):
    """A real Deck server on loopback over the fixture's app, and the CLI flags that reach it. Sets test.home and
    test.requests (every request path the server was asked for)."""
    test.requests = []

    class Handler(deck_pwa.make_handler(test.app)):
        def do_GET(self):
            test.requests.append(self.path)
            super().do_GET()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    test.addCleanup(thread.join, 2)
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    test.home = Path(test.td.name) / "herdr-home"
    test.home.mkdir(mode=0o700)
    token = Path(test.td.name) / "deck.token"
    token.write_text(ledger.TOKEN + "\n", encoding="utf-8")
    os.chmod(token, 0o600)
    return ["--url", f"http://127.0.0.1:{srv.server_address[1]}", "--token-file", str(token), "--json"]


class GateOwnerTests(unittest.TestCase):
    """Finding 1. The envelope's `business` and the file name (<id>-<sequence>.json) are the same configured id,
    exactly, or the drop is closed before anything runs."""

    def setUp(self) -> None:
        # The focus writer refuses world-writable ancestors, TMPDIR included (as tests/test_focus_cli.py does).
        self.td = tempfile.TemporaryDirectory(prefix="steer-r6-test-", dir=Path.home())
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir(mode=0o700)
        self.d = desk_d.DeskDaemon(self.root / "desk.db", transport=mock.Mock())
        self.addCleanup(self.d.close)

    def drop(self, stem: str, business, card: dict):
        directory = self.inbox / f"{stem}.d"
        directory.mkdir(mode=0o700)
        raw = json.dumps(card).encode()
        payload = directory / "card.json"
        payload.write_bytes(raw)
        sender = f"{business}-orchestrator" if isinstance(business, str) else "ops-orchestrator"
        (self.inbox / f"{stem}.json").write_text(json.dumps({
            "id": stem, "business": business, "from": sender.strip().lower(), "text": "desk-card",
            "file": {"path": str(payload), "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()},
        }))

    def ingest(self):
        return inbox_sync.ingest_business_card_drops(self.d, self.inbox)

    def outcome(self, stem: str):
        row = self.d.conn.execute("SELECT value FROM meta WHERE key = ?", (f"inbox_card:{stem}.json",)).fetchone()
        return row["value"] if row else None

    def waiting(self, owner="ops"):
        code = self.d.create_item(owner=owner, target_agent=f"{owner}-orchestrator", kind="question", subject="Ship?", body="b")["code"]
        self.d.conn.execute("UPDATE items SET status = 'delivered', reply_text = 'steer: go', resolved_at = created_at WHERE code = ?", (code,))
        self.d.conn.commit()
        return code

    def ack_meta(self, code):
        return self.d.conn.execute("SELECT 1 FROM meta WHERE key = ?", (f"waiting_ack:{code}",)).fetchone()

    def test_an_unknown_respelled_or_unnumbered_owner_authorises_nothing(self) -> None:
        code = self.waiting()
        ack = {"action": "ack", "code": code, "status": "on it"}
        # (file stem, envelope business). On 2614033 each of these was accepted as `ops`: an unknown file-name owner
        # was ignored, the business was lowercased and stripped, and the stem was only split at its first hyphen.
        bad = [("nobody-0001", "ops"), ("ops-0002", "Ops"), ("ops-0003", " ops "), ("ops-0004", "OPS"),
               ("Ops-0005", "ops"), ("ops-abc", "ops"), ("ops", "ops"), ("ops-", "ops"), ("ops-7x", "ops"),
               ("product-0006", "ops"), ("ops-0007", None), ("ops-0008", ["ops"]), ("ops-0009", 7)]
        for stem, business in bad:
            self.drop(stem, business, ack)
        self.assertEqual(self.ingest(), [])
        for stem, business in bad:
            with self.subTest(stem=stem, business=business):
                self.assertEqual(self.outcome(stem), "owner-mismatch")
                self.assertTrue(json.loads((self.inbox / f"{stem}.json").read_text())["done"], "the envelope is closed")
        self.assertIsNone(self.ack_meta(code), "no ack was recorded for the card")
        self.d.transport.deliver.assert_not_called()
        # The gate's own spelling still works: the configured id in both places, then the sequence.
        self.drop("ops-0010", "ops", ack)
        self.ingest()
        self.assertEqual(self.outcome("ops-0010"), f"acked:{code}")
        self.assertIsNotNone(self.ack_meta(code))

    def test_focus_fold_and_an_alert_update_need_the_exact_owner_too(self) -> None:
        state_dir = self.root
        focus_state.save_focus_entry(state_dir, "ops", {"headline": "Ops goal"}, allowed_owners=desk_d.OWNERS)
        keep, into = (self.d.create_item(owner="ops", target_agent="ops-orchestrator", kind="question", subject=s, body="b")["code"]
                      for s in ("Fold me", "Into me"))
        alert = self.d.upsert_alert_item(owner="ops", alert_key="disk:root", subject="Disk filling", body="80% used",
                                         alert_meta={"alert_key": "disk:root", "severity": "watch"})["code"]
        drops = {
            "focus_clear": {"kind": "focus_clear"},
            "focus_set": {"kind": "focus_set", "entry": {"headline": "Taken over"}},
            "fold": {"action": "fold", "fold_codes": [keep], "into_code": into},
            "alert": {"kind": "notice", "subject": "Breakdown", "body": "replaced by a stranger", "parent_code": alert},
        }
        before = (self.d.conn.execute("SELECT code, status, folded_into, body FROM items ORDER BY id").fetchall(),
                  focus_state.load_focus_state(state_dir, allowed_owners=desk_d.OWNERS))
        # On 2614033 `Ops` was lowercased to ops, and a file named for nobody was waved through.
        for n, (stem_owner, business) in enumerate((("ops", "Ops"), ("nobody", "ops"), ("ops", " ops"))):
            for name, card in drops.items():
                self.drop(f"{stem_owner}-{n}{len(name):03}", business, card)
        self.assertEqual(self.ingest(), [])
        after = (self.d.conn.execute("SELECT code, status, folded_into, body FROM items ORDER BY id").fetchall(),
                 focus_state.load_focus_state(state_dir, allowed_owners=desk_d.OWNERS))
        self.assertEqual([tuple(r) for r in after[0]], [tuple(r) for r in before[0]], "nothing folded, no alert rewritten")
        self.assertEqual(after[1], before[1], "the focus headline is untouched")
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'inbox_card:%' AND value != 'owner-mismatch'").fetchone()[0], 0)
        self.d.transport.deliver.assert_not_called()

    def test_a_hyphenated_id_is_read_up_to_its_final_number(self) -> None:
        # `home` and `home-lab` are two workspaces. On 2614033 the file name was split at its first hyphen, so a file
        # the gate wrote for home-lab read as `home` and agreed with an envelope that said home.
        extra = {"home": ("H", "home-orchestrator", ("home",), "Home"),
                 "home-lab": ("L", "home-lab-orchestrator", ("home-lab",), "Home lab")}
        with mock.patch.dict(desk_d.OWNERS, extra):
            codes = {owner: self.waiting(owner) for owner in extra}
            self.drop("home-lab-0001", "home", {"action": "ack", "code": codes["home"], "status": "spoofed"})
            self.drop("home-0002", "home-lab", {"action": "ack", "code": codes["home-lab"], "status": "spoofed"})
            self.drop("home-lab-0003", "home-lab", {"action": "ack", "code": codes["home-lab"], "status": "lab is on it"})
            self.drop("home-0004", "home", {"action": "ack", "code": codes["home"], "status": "home is on it"})
            self.ingest()
        self.assertEqual([self.outcome(s) for s in ("home-lab-0001", "home-0002", "home-lab-0003", "home-0004")],
                         ["owner-mismatch", "owner-mismatch", f"acked:{codes['home-lab']}", f"acked:{codes['home']}"])
        acks = {owner: json.loads(self.d.conn.execute("SELECT value FROM meta WHERE key = ?", (f"waiting_ack:{code}",)).fetchone()[0])["status"]
                for owner, code in codes.items()}
        self.assertEqual(acks, {"home": "home is on it", "home-lab": "lab is on it"})


class RetiredQueueTests(ledger.RoundFiveFixture):
    """Finding 2. A queued row is no proof its workspace still exists: it is stopped inside the claiming transaction,
    before the transport or the file sender is called."""

    def setUp(self) -> None:
        super().setUp()
        self.sent = Recorder()
        self.d.transport = self.sent

    def decide(self, owner):
        code = self.open_card(owner, f"{owner} decides", kind="question")
        self.d.decide_item(code, "approve")
        return code

    def deliveries(self):
        return {r["owner"]: (r["status"], r["last_error"]) for r in self.d.conn.execute("SELECT owner, status, last_error FROM deliveries")}

    def test_queued_text_is_held_not_sent_once_its_workspace_is_retired(self) -> None:
        gone, kept = self.decide("ops"), self.decide("product")
        self.assertEqual(self.deliveries(), {"ops": ("queued", None), "product": ("queued", None)})
        failures = []
        with retired("ops"):
            counts = self.d.drain_deliveries(on_failure=failures.append)
            # On 2614033 the stored owner and terminal were handed to the transport: ops-orchestrator got the text.
            self.assertEqual(self.sent.calls, [("product", "product-orchestrator")])
            self.assertEqual(self.deliveries(), {"ops": ("held", desk_d.RETIRED_OWNER_QUEUE_ERROR), "product": ("delivered", None)})
            self.assertEqual((counts["held"], counts["delivered"]), (1, 1))
            self.assertEqual([(f["code"], f["owner"], f["status"]) for f in failures], [(gone, "ops", "held")])
            # Retry puts it back in the queue; the next drain holds it again, still without a send.
            held_id = self.d.conn.execute("SELECT id FROM deliveries WHERE owner = 'ops'").fetchone()[0]
            self.d.retry_delivery(held_id)
            self.d.drain_deliveries()
            self.assertEqual(self.deliveries()["ops"], ("held", desk_d.RETIRED_OWNER_QUEUE_ERROR))
            self.assertEqual(len(self.sent.calls), 1)
        self.assertEqual(self.d.conn.execute("SELECT status FROM items WHERE code = ?", (kept,)).fetchone()[0], "delivered")
        # Back in today's config, the operator's Retry sends it.
        self.d.retry_delivery(held_id)
        self.d.drain_deliveries()
        self.assertEqual(self.sent.calls[1:], [("ops", "ops-orchestrator")])

    def test_text_queued_for_a_card_whose_own_workspace_is_retired_is_held(self) -> None:
        # The row says `ops` (live) and names ops's terminal, but its card belongs to the retired `Ops`.
        code = self.decide("ops")
        self.d.conn.execute("UPDATE items SET owner = 'Ops' WHERE code = ?", (code,))
        self.d.conn.commit()
        counts = self.d.drain_deliveries()
        self.assertEqual((self.sent.calls, counts["held"], counts["delivered"]), ([], 1, 0))
        self.assertEqual(self.deliveries(), {"ops": ("held", desk_d.RETIRED_OWNER_QUEUE_ERROR)})

    def attach(self, owner, name):
        code = self.open_card(owner, f"{owner} file {name}", kind="question")
        item_id = self.d.conn.execute("SELECT id FROM items WHERE code = ?", (code,)).fetchone()[0]
        rows = self.d.enqueue_attachment_deliveries(item_id, owner, f"{owner}-orchestrator", [
            {"name": name, "path": f"uploads/{name}", "sha256": hashlib.sha256(name.encode()).hexdigest(), "size": 3}])
        return code, rows[0]

    def attachment(self, row):
        got = self.d.conn.execute("SELECT status, last_error FROM attachment_deliveries WHERE id = ?", (row["id"],)).fetchone()
        return got["status"], got["last_error"]

    def test_queued_files_fail_unsent_on_every_claim_path(self) -> None:
        self.app.file_sender = self.sent.send_files
        _, by_id = self.attach("ops", "by-id.png")
        _, next_due = self.attach("ops", "next-due.png")
        _, drained = self.attach("ops", "drained.png")
        _, via_app = self.attach("ops", "via-app.png")
        _, kept = self.attach("product", "kept.png")
        failed = ("failed", desk_d.RETIRED_OWNER_QUEUE_ERROR)
        with retired("ops"):
            # On 2614033 each of these claimed the row and the sender was called with owner `ops`.
            self.assertIsNone(self.d.claim_attachment_delivery(by_id["id"]))
            self.assertEqual([self.attachment(r) for r in (by_id, next_due, drained, via_app)], [failed] * 4,
                             "one claim stops every queued file of the retired workspace")
            self.assertEqual(self.attachment(kept), ("queued", None))
            self.assertEqual(self.app._run_claimed_attachment_send(via_app).get("skipped"), True)
            out = self.d.drain_attachment_deliveries(file_sender=self.sent.send_files)
            self.assertEqual([r["name"] for r in out], ["kept.png"], "the live workspace's file still goes out")
            self.assertIsNone(self.d.claim_next_due_attachment_delivery())
        self.assertEqual(self.sent.calls, [("product", "product-orchestrator", ["kept.png"])])
        self.assertEqual([self.attachment(r) for r in (by_id, next_due, drained, via_app)], [failed] * 4)

    def test_a_file_queued_for_a_card_of_a_retired_workspace_fails_unsent(self) -> None:
        code, row = self.attach("ops", "twin.png")
        self.d.conn.execute("UPDATE items SET owner = 'Ops' WHERE code = ?", (code,))
        self.d.conn.commit()
        self.assertEqual(self.d.drain_attachment_deliveries(file_sender=self.sent.send_files), [])
        self.assertEqual((self.sent.calls, self.attachment(row)), ([], ("failed", desk_d.RETIRED_OWNER_QUEUE_ERROR)))


class RetiredCardIsReadOnlyTests(ledger.RoundFiveFixture):
    """Finding 3. One code, one row, nothing ambiguous: the row's workspace is simply not in today's config. On
    2614033 park and dismiss succeeded on it, and dismiss wrote its key even for a code no row carries."""

    def setUp(self) -> None:
        super().setUp()
        self.action = self.open_card("ops", "Retired open action")
        self.snoozed = self.open_card("ops", "Retired snoozed card", kind="question")
        self.answered = self.open_card("ops", "Retired answered card", kind="question")
        self.waiting = self.card(owner="ops", subject="Retired waiting card", reply="steer: go", at=ago(minutes=9))
        self.until = ago(hours=-3)
        self.d.conn.execute("UPDATE items SET snoozed_until = ?, snooze_token = 'tok-r6' WHERE code = ?", (self.until, self.snoozed))
        self.d.conn.execute("UPDATE items SET status = 'answered', decision_id = 'dec-r6', reply_text = 'approve' WHERE code = ?", (self.answered,))
        self.d.conn.execute("UPDATE items SET owner = 'Ops' WHERE code IN (?, ?, ?, ?)",
                            (self.action, self.snoozed, self.answered, self.waiting))
        self.d.conn.commit()

    def writes(self):
        return (
            ("park", lambda: self.app.park_action(self.action, parked=True)),
            ("unpark", lambda: self.app.park_action(self.action, parked=False)),
            ("snooze", lambda: self.app.snooze(self.action, preset="1h")),
            ("snooze until", lambda: self.d.snooze_item(self.action, ago(hours=-1))),
            ("unsnooze", lambda: self.app.unsnooze(self.snoozed)),
            ("unsnooze, compare and clear", lambda: self.app.unsnooze(
                self.snoozed, expected_snoozed_until=self.until, expected_snooze_token="tok-r6")),
            ("undo", lambda: self.app.undo(self.answered, decision_id="dec-r6")),
            ("dismiss", lambda: self.app.dismiss_waiting(self.waiting)),
            ("dismiss by lowercase code", lambda: self.app.dismiss_waiting(self.waiting.lower())),
        )

    def test_no_mutation_lands_on_a_retired_workspaces_card(self) -> None:
        before = self.state()
        for name, write in self.writes():
            with self.subTest(write=name):
                with self.assertRaisesRegex(ValueError, "not in today's config .*read-only"):
                    write()
                self.assertEqual(self.state(), before, f"{name}: nothing was written")
                self.assertFalse(self.d.conn.in_transaction, name)

    def test_dismiss_writes_nothing_for_a_code_no_row_carries(self) -> None:
        before = self.state()
        for code in ("ZZ9", "zz9"):
            with self.subTest(code=code), self.assertRaises(KeyError):
                self.app.dismiss_waiting(code)
        with self.assertRaises(ValueError):
            self.app.dismiss_waiting("  ")
        self.assertEqual(self.state(), before, "on 2614033 dismissed_waiting:ZZ9 was written for a card that does not exist")

    def test_the_http_routes_refuse_them(self) -> None:
        get = ledger.serve(self, self.td.name, self.app)
        before = self.state()
        for path, body in ((f"/api/item/{self.action}/park", {"parked": True}),
                           ("/api/snooze", {"code": self.action, "preset": "1h"}),
                           ("/api/unsnooze", {"code": self.snoozed}),
                           ("/api/undo", {"code": self.answered, "decision_id": "dec-r6"}),
                           ("/api/waiting/dismiss", {"code": self.waiting})):
            with self.subTest(path=path):
                status, out = get(path, post=body)
                self.assertEqual(status, 400, out)
                self.assertIn("read-only", out.get("error", ""))
        self.assertEqual(get("/api/waiting/dismiss", post={"code": "ZZ9"})[0], 404)
        self.assertEqual(self.state(), before)

    def test_a_live_workspaces_card_still_takes_every_one_of_them(self) -> None:
        action = self.open_card("ops", "Live action")
        waiting = self.card(owner="ops", subject="Live waiting", reply="steer: go", at=ago(minutes=5))
        self.assertTrue(self.app.park_action(action, parked=True)["parked"])
        self.assertFalse(self.app.park_action(action, parked=False)["parked"])
        snoozed = self.app.snooze(action, preset="1h")
        self.assertIsNone(self.app.unsnooze(action, expected_snooze_token=snoozed["snooze_token"])["snoozed_until"])
        decided = self.d.decide_item(self.open_card("ops", "Live question", kind="question"), "approve", delay_seconds=6)
        self.assertTrue(self.app.undo(decided["code"], decision_id=decided["decision_id"])["undone"])
        self.assertEqual(self.app.dismiss_waiting(waiting.lower()), {"code": waiting, "dismissed": True})
        self.assertIsNotNone(self.d.conn.execute("SELECT 1 FROM meta WHERE key = ?", (f"dismissed_waiting:{waiting}",)).fetchone())


class StructuredOwnerTests(ledger.RoundFiveFixture):
    """Finding 4. `infra` is an alias of ops: something the operator may type ("infra: ..."). As a structured owner
    (the dump selector, a router route, the History filter) it names no workspace."""

    def setUp(self) -> None:
        super().setUp()
        self.assertIn("infra", desk_d.OWNERS["ops"][2], "the starter config gives ops the alias `infra`")
        self.assertNotIn("infra", desk_d.OWNERS)

    def counts(self):
        return self.state(), self.d.conn.execute("SELECT COUNT(*) FROM inbound").fetchone()[0]

    def test_an_alias_is_not_an_owner_id(self) -> None:
        before = self.counts()
        # On 2614033 each of these resolved `infra` through the alias table and went to ops.
        self.assertIsNone(desk_d.router_route_owner({"owner": "infra"}))
        self.assertIsNone(deck_attachments.resolve_explicit_attachment_owner("x", explicit_owner="infra"))
        with self.assertRaisesRegex(ValueError, "unknown owner"):
            self.app.submit_dump("please look at the deploy", owner="infra")
        with self.assertRaisesRegex(ValueError, "unknown owner"):
            deck_views.query_recent_activity(self.d, tz_name="UTC", owner="infra")
        get = ledger.serve(self, self.td.name, self.app)
        status, out = get("/api/dump", post={"text": "please look at the deploy", "owner": "infra"})
        self.assertEqual((status, out.get("routes")), (400, None), out)
        self.assertEqual(get("/api/recent?owner=infra")[0], 400)
        self.assertEqual(self.counts(), before, "nothing was stored, routed or queued")
        # A router that answers with an alias routes nothing; the operator is asked.
        self.d.brain_dump_router = lambda payload: [{"action": "route", "owner": "infra", "text": payload["text"]}]
        res = self.d.ingest_inbound(rowid=9301, text="please look at the deploy")
        self.assertEqual((res["status"], res["routes"]), ("needs_clarify", []))
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 0)

    def test_typed_text_keeps_its_aliases(self) -> None:
        self.assertEqual((desk_d.dump_prefix_owner("infra: check the deploy"), desk_d.dump_prefix_owner("Infra: x")), ("ops", "ops"))
        res = self.app.submit_dump("infra: check the deploy")
        self.assertEqual([(r["action"], r["owner"]) for r in res["routes"]], [("route", "ops")], res)
        self.assertEqual(self.app.submit_dump("check it again", owner="ops")["routes"][0]["owner"], "ops", "and the id itself")

    def test_a_selector_that_is_not_an_id_is_refused_not_dropped(self) -> None:
        get = ledger.serve(self, self.td.name, self.app)
        before = self.counts()
        # "ops: ..." is addressed by its typed prefix. On 2614033 a falsy selector was read as "no selector", so the
        # request went through (200) and was routed to ops.
        for owner in (False, 0, [], {}, "", 0.0, True, 7, ["ops"], {"id": "ops"}):
            with self.subTest(owner=owner):
                status, out = get("/api/dump", post={"text": "ops: check the deploy", "owner": owner})
                self.assertEqual((status, out.get("routes")), (400, None), out)
                self.assertIsNone(deck_attachments.resolve_explicit_attachment_owner("ops: check the deploy", explicit_owner=owner))
                self.assertIsNone(desk_d.router_route_owner({"owner": owner}))
                with self.assertRaises(ValueError):
                    self.app.submit_dump("ops: check the deploy", owner=owner)
        self.assertEqual(self.counts(), before)
        # Absent and null are the two ways to send no selector.
        for body in ({"text": "ops: check the deploy"}, {"text": "ops: and again", "owner": None}):
            status, out = get("/api/dump", post=body)
            self.assertEqual((status, [r["owner"] for r in out["routes"]]), (200, ["ops"]), out)


class RemoteShowOwnerTests(ledger.RoundFiveFixture):
    """`steer show <CODE> --owner <id>` over HTTP. On 2614033 the owner was only compared after the fact, so the
    server was asked for the bare code and answered 409 for a code two workspaces share."""

    def cli(self, argv):
        return run_cli(argv, override_user="remote-laptop", herdr_app_home=self.home)

    def test_the_owner_reaches_the_server_and_picks_the_card(self) -> None:
        code = self.archived_twins()  # one code: an `ops` card and a retired `Ops` card
        remote = remote_flags(self)
        for owner, subject in (("ops", "ops root"), ("Ops", "Ops root")):
            with self.subTest(owner=owner):
                rc, out, err = self.cli(["show", code, "--owner", owner, *remote])
                self.assertEqual(rc, 0, err + out)
                card = json.loads(out)["card"]
                self.assertEqual((card["owner"], card["subject"]), (owner, subject))
        rc, out, err = self.cli(["show", code, *remote])
        self.assertNotEqual(rc, 0, "without --owner a shared code is still refused, never guessed")
        rc, out, err = self.cli(["show", code, "--owner", "product", *remote])
        self.assertNotEqual(rc, 0, "and a workspace that has no such card gets none")


class RetiredDumpUndoTests(ledger.RoundFiveFixture):
    """Security HOLD on 18926bf, 1. A dump's undo token is not a licence to write to a retired workspace: undo_dumps
    read its rows without the live-owner check, so a valid token still deleted a retired dump and its queued legs."""

    def setUp(self) -> None:
        super().setUp()
        # One thought split across two workspaces: two dump rows and two queued legs under one undo token.
        text = "restart the box and ship the page"
        self.res = self.d.submit_pwa_dump(text=text, delay_seconds=30, precomputed_routes=[
            {"action": "route", "owner": "ops", "text": "restart the box"},
            {"action": "route", "owner": "product", "text": "ship the page"},
        ])
        self.codes = list(self.res["undo_codes"])
        self.token = self.res["undo_token"]
        owners = dict(self.d.conn.execute("SELECT code, owner FROM items WHERE kind = 'dump'").fetchall())
        self.assertEqual(sorted(owners.values()), ["ops", "product"], self.res)
        self.live = next(c for c in self.codes if owners[c] == "ops")
        self.gone = next(c for c in self.codes if owners[c] == "product")

    def everything(self):
        q = self.d.conn.execute
        return (
            [tuple(r) for r in q("SELECT id, code, owner, kind, status, undo_token FROM items ORDER BY id")],
            [tuple(r) for r in q("SELECT id, item_id, owner, status FROM deliveries ORDER BY id")],
            [tuple(r) for r in q("SELECT rowid, status, route_method, text, undo_token FROM inbound ORDER BY rowid")],
        )

    def test_a_mixed_live_and_retired_batch_stays_intact(self) -> None:
        before = self.everything()
        self.assertEqual((len(before[0]), len(before[1])), (2, 2))
        gone_id = self.d.conn.execute("SELECT id FROM items WHERE code = ?", (self.gone,)).fetchone()[0]
        get = ledger.serve(self, self.td.name, self.app)
        with retired("product"):
            for name, keys in (("live first", [self.live, self.gone]), ("retired first", [self.gone, self.live]),
                               ("the retired dump alone", [self.gone]), ("by row id", [self.live, gone_id]),
                               ("by lowercase code", [self.gone.lower()])):
                with self.subTest(batch=name):
                    with self.assertRaisesRegex(ValueError, "not in today's config .*read-only"):
                        self.d.undo_dumps(keys, undo_token=self.token)
                    self.assertFalse(self.d.conn.in_transaction)
                    with self.assertRaisesRegex(ValueError, "read-only"):
                        self.app.undo_dump(keys, undo_token=self.token)
                    status, out = get("/api/dump/undo", post={"codes": keys, "undo_token": self.token})
                    self.assertEqual(status, 400, out)
                    self.assertEqual(self.everything(), before, "on 18926bf the retired dump and its queued leg were deleted")
        # Back in today's config the same token undoes the whole thought.
        self.assertEqual(sorted(self.app.undo_dump(self.codes, undo_token=self.token)["codes"]), sorted(self.codes))
        self.assertEqual(self.everything()[:2], ([], []))

    def test_the_live_member_alone_is_still_undone(self) -> None:
        with retired("product"):
            self.assertEqual(self.app.undo_dump([self.live], undo_token=self.token)["codes"], [self.live])
        rows, legs, _ = self.everything()
        self.assertEqual(([r[1] for r in rows], [leg[2] for leg in legs]), ([self.gone], ["product"]))


class DismissKeyTests(ledger.RoundFiveFixture):
    """Security HOLD on 18926bf, 4. The resolver also finds a row by its numeric id, and dismiss then wrote
    dismissed_waiting:<id> and cleared catch-up's key for <id>: the card stayed on Working, the wrong keys moved."""

    def setUp(self) -> None:
        super().setUp()
        self.code = self.card(owner="ops", subject="Waiting card", reply="steer: go", at=ago(minutes=9))
        self.rid = self.d.conn.execute("SELECT id FROM items WHERE code = ?", (self.code,)).fetchone()[0]
        self.catchup = desk_d.CATCHUP_EXEC_META_PREFIX
        self.meta(f"{self.catchup}{self.code}")
        self.meta(f"{self.catchup}{self.rid}")  # some other bookkeeping that happens to be spelled like the row id

    def keys(self):
        return [r[0] for r in self.d.conn.execute(
            "SELECT key FROM meta WHERE key LIKE 'dismissed_waiting:%' OR key LIKE ? ORDER BY key", (self.catchup + "%",))]

    def test_a_row_id_is_not_a_card_code(self) -> None:
        before = self.keys()
        get = ledger.serve(self, self.td.name, self.app)
        for key in (str(self.rid), self.rid, f" {self.rid} "):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "row id, not a card code"):
                    self.app.dismiss_waiting(key)
                status, out = get("/api/waiting/dismiss", post={"code": key})
                self.assertEqual(status, 400, out)
                self.assertEqual(self.keys(), before, "on 18926bf dismissed_waiting:<id> was written and <id>'s catch-up key cleared")
        self.assertFalse(self.d.conn.in_transaction)

    def test_both_keys_and_the_answer_carry_the_cards_own_code(self) -> None:
        for typed in (self.code.lower(), f"  {self.code} "):
            with self.subTest(typed=typed):
                self.d.conn.execute("DELETE FROM meta WHERE key LIKE 'dismissed_waiting:%'")
                self.meta(f"{self.catchup}{self.code}")
                self.assertEqual(self.app.dismiss_waiting(typed), {"code": self.code, "dismissed": True})
                self.assertEqual(self.keys(), [f"{self.catchup}{self.rid}", f"dismissed_waiting:{self.code}"])
        status, out = ledger.serve(self, self.td.name, self.app)("/api/waiting/dismiss", post={"code": self.code.lower()})
        self.assertEqual((status, out.get("code")), (200, self.code), out)


class SuppliedOwnerTests(ledger.RoundFiveFixture):
    """Security HOLD on 18926bf, 2. Only an omitted owner means "every workspace". A supplied one is kept exactly as
    supplied, blanks and padding included: on 18926bf `?owner=` listed every workspace, ` ops` was trimmed into `ops`,
    and a blank Detail or `steer show --owner ''` selector became the unscoped lookup."""

    def setUp(self) -> None:
        super().setUp()
        self.shared = self.archived_twins()  # one code: an `ops` card and a retired `Ops` card
        self.only = self.card(owner="product", subject="product only", reply="steer: go", at=ago(minutes=30))
        self.get = ledger.serve(self, self.td.name, self.app)

    def owners(self, query):
        status, out = self.get(f"/api/recent?window=all&{query}")
        return status, sorted({str(i["owner"]) for i in out.get("items", [])})

    def test_history_lists_every_workspace_only_when_no_owner_is_supplied(self) -> None:
        for group in ("", "group=thread&"):
            with self.subTest(group=group):
                self.assertEqual(self.owners(f"{group}limit=25"), (200, ["Ops", "ops", "product"]))
                # A supplied id, exactly: today's workspace, and (for a History card) the archived one too.
                self.assertEqual(self.owners(f"{group}owner=ops"), (200, ["ops"]))
                self.assertEqual(self.owners(f"{group}owner=product"), (200, ["product"]))
                for blank in ("owner=", "owner=%20", "owner=%20ops", "owner=ops%20", "owner=%20ops%20", "owner=%09ops",
                              "owner=ops&owner=product", "owner=&owner=ops", "owner=ops&owner="):
                    with self.subTest(query=blank):
                        self.assertEqual(self.owners(group + blank), (400, []))
        self.assertEqual(self.owners("group=thread&owner=Ops"), (200, ["Ops"]), "an archived id still pages, exactly")
        self.assertEqual(self.owners("group=thread&owner=OPS"), (200, []), "and a third spelling is a third id: no rows of the others")
        for other in ("owner=Ops", "owner=OPS"):
            self.assertEqual(self.owners(other)[0], 400, "the flat feed takes a workspace of today's config only")

    def test_detail_stays_scoped_when_the_owner_is_blank_or_padded(self) -> None:
        self.assertEqual(self.get(f"/api/item/{self.only}")[0], 200)
        self.assertEqual(self.get(f"/api/item/{self.shared}")[0], 409)
        for owner, subject in (("ops", "ops root"), ("Ops", "Ops root")):
            status, out = self.get(f"/api/item/{self.shared}?owner={owner}")
            self.assertEqual((status, out.get("owner"), out.get("subject")), (200, owner, subject))
        self.assertEqual(self.get(f"/api/item/{self.only}?owner=product")[0], 200)
        for query in ("owner=", "owner=%20", "owner=%20product", "owner=product%20", "owner=product&owner=product",
                      "owner=&owner=product", "x=1&owner="):
            with self.subTest(query=query):
                # A unique code: on 18926bf `?owner=` fell back to the unscoped lookup and answered 200.
                self.assertEqual(self.get(f"/api/item/{self.only}?{query}")[0], 400)
                self.assertEqual(self.get(f"/api/item/{self.shared}?{query}")[0], 400)

    def test_remote_show_never_drops_a_supplied_owner(self) -> None:
        remote = remote_flags(self)

        def show(*flags):
            del self.requests[:]
            rc, out, err = run_cli(["show", self.only, *flags, *remote], override_user="remote-laptop", herdr_app_home=self.home)
            return rc, out, err, [p for p in self.requests if p.startswith("/api/item/")]

        rc, out, err, asked = show()
        self.assertEqual((rc, asked), (0, [f"/api/item/{self.only}"]), err + out)
        rc, out, err, asked = show("--owner", "product")
        self.assertEqual((rc, asked), (0, [f"/api/item/{self.only}?owner=product"]), err + out)
        for flag in ("--owner", "--business"):
            with self.subTest(flag=flag):
                # On 18926bf a blank became "no owner": the server was asked for the bare code and the card came back.
                rc, out, err, asked = show(flag, "")
                self.assertNotEqual(rc, 0, out)
                self.assertEqual(asked, [], "a blank selector is refused before any lookup")
                self.assertIn("is empty", err + out)
                for padded in (" product", "product ", " "):
                    rc, out, err, asked = show(flag, padded)
                    self.assertNotEqual(rc, 0, f"{padded!r}: {out}")
                    self.assertEqual(asked, [f"/api/item/{self.only}?owner={padded.replace(' ', '%20')}"],
                                     "sent as supplied, and refused by the server")
        rc, out, err, asked = show("--business", "", "--owner", "product")
        self.assertNotEqual(rc, 0, "a blank --business is not skipped in favour of --owner")

    def test_owner_and_business_are_one_selector_given_once(self) -> None:
        """Security HOLD on 83a2aaf, 1. `--business product --owner ops`, `--business product --owner ''` and
        `--owner '' --owner product` all returned the product card: the first flag read won and the other was
        never looked at. A second occurrence of either flag is now a parse error, before any request."""
        remote = remote_flags(self)
        db = Path(self.td.name) / "desk.db"
        twice = (
            ("--business", "product", "--owner", "ops"),
            ("--business", "product", "--owner", ""),
            ("--owner", "", "--owner", "product"),
            ("--owner", "product", "--owner", "product"),
            ("--owner", "ops", "--business", "product"),
            ("--business", "ops", "--business", "product"),
            ("--owner=ops", "--business=product"),
            ("--own", "product", "--bus", "product"),
        )
        for flags in twice:
            with self.subTest(flags=flags):
                del self.requests[:]
                rc, out, err = run_cli(["show", self.only, *flags, *remote], override_user="remote-laptop", herdr_app_home=self.home)
                self.assertEqual((rc, out), (2, ""), err)
                self.assertEqual(self.requests, [], "refused at parse time: the server is never asked")
                self.assertIn("once", err)
                for argv in (("show", self.only), ("actions",), ("open",)):
                    rc, out, err = run_cli([*argv, *flags, "--db", str(db), "--json"], override_user=steer_cli.OPERATOR_USERNAME)
                    self.assertEqual((rc, out), (2, ""), f"{argv}: {err}")
        # Once is still fine, by either name, in any position.
        for flags in (("--owner", "product"), ("--business", "product"), ("--owner=product",)):
            rc, out, err = run_cli(["show", *flags, self.only, *remote], override_user="remote-laptop", herdr_app_home=self.home)
            self.assertEqual((rc, json.loads(out)["card"]["owner"]), (0, "product"), err)

    def test_every_owner_option_of_the_cli_is_that_selector(self) -> None:
        def walk(parser, path):
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    for name, sub in action.choices.items():
                        yield from walk(sub, [*path, name])
                elif {"--owner", "--business"} & set(action.option_strings):
                    yield " ".join(path), action

        found = list(walk(steer_cli.build_parser(), []))
        verbs = {path for path, _ in found}
        self.assertTrue({"show", "open", "actions", "alert", "fold", "ack", "focus set"} <= verbs, verbs)
        for path, action in found:
            with self.subTest(verb=path, option=action.option_strings):
                self.assertIsInstance(action, steer_cli.OwnerSelector)
                self.assertIsNone(action.default, "omission stays the default")
        parser = steer_cli.build_parser()
        for argv in (["focus", "show", "--owner", "ops", "--owner", "ops"], ["alert", "--key", "k", "--owner", "ops", "--owner", "product"]):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                parser.parse_args(argv)
            self.assertEqual(stop.exception.code, 2)

    def test_local_reads_never_drop_a_supplied_owner(self) -> None:
        db = Path(self.td.name) / "desk.db"
        action = self.open_card("product", "product action")

        def cli(*argv):
            return run_cli([*argv, "--db", str(db), "--json"], override_user=steer_cli.OPERATOR_USERNAME)

        with mock.patch.object(steer_cli, "ALL_OWNERS", frozenset(desk_d.OWNERS)):
            rc, out, err = cli("show", self.only)
            self.assertEqual((rc, json.loads(out)["card"]["owner"]), (0, "product"), err)
            rc, out, err = cli("actions")
            self.assertEqual((rc, [a["code"] for a in json.loads(out)["actions"]]), (0, [action]), err)
            rc, out, err = cli("actions", "--owner", "ops")
            self.assertEqual((rc, json.loads(out)["actions"]), (0, []), err)
            for flag in ("--owner", "--business"):
                for argv in (("show", self.only), ("actions",), ("open",)):
                    for value in ("", " ", " product", "product "):
                        with self.subTest(argv=argv, flag=flag, value=value):
                            rc, out, err = cli(*argv, flag, value)
                            self.assertNotEqual(rc, 0, f"on 18926bf a blank listed every workspace: {out}")
                            self.assertRegex(err + out, "is empty|unknown owner")


if __name__ == "__main__":
    unittest.main()
