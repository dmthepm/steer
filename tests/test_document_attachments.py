"""Document upload signatures, limits, screening, staging and HTTP transport."""
import base64
import hashlib
import io
import json
import stat
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import deck_attachments as attachments
import deck_pwa
import desk_d
import steer_config
from tests.test_slice3_media import PY_READ_ATTACHMENT
import subprocess
import sys


def wire(name, blob):
    return {"name": name, "data_b64": base64.b64encode(blob).decode("ascii")}


def office(root, count=2):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(root + "document.xml", "<document/>")
        for n in range(count - 2):
            archive.writestr(f"extra/{n}", b"")
    return buf.getvalue()


class DocumentValidationTests(unittest.TestCase):
    def test_valid_documents_are_binary_and_text_is_full_before_truncation(self):
        for ext, blob in [("pdf", b"%PDF-1.7\n"), ("docx", office("word/")),
                          ("xlsx", office("xl/")), ("pptx", office("ppt/"))]:
            with self.subTest(ext=ext):
                decoded, notes, texts = attachments.decode_dump_attachments([wire("report." + ext, blob)])
                self.assertEqual(decoded[0]["blob"], blob)
                self.assertFalse(decoded[0]["is_image"])
                self.assertEqual((notes, texts), ([], []))
        for ext in ("csv", "json"):
            blob = b"ordinary content\n" * 1000
            decoded, notes, texts = attachments.decode_dump_attachments([wire("data." + ext, blob)])
            self.assertEqual(texts, [blob.decode().strip()])
            self.assertIn("truncated; full file attached", notes[0])
            self.assertEqual(decoded[0]["size"], len(blob))

    def test_spoofs_corrupt_archives_and_excess_members_fail_closed(self):
        cases = [("pdf", b"<script>bad</script>"), ("docx", b"ordinary text"),
                 ("docx", b"PK\x03\x04broken"), ("docx", office("xl/")),
                 ("docx", office("word/", 2001))]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("word/document.xml", "<document/>")
        cases.append(("docx", buf.getvalue()))
        for ext, blob in cases:
            with self.subTest(ext=ext, size=len(blob)):
                with self.assertRaises(ValueError):
                    attachments.decode_dump_attachments([wire("bad." + ext, blob)])
        attachments.decode_dump_attachments([wire("boundary.docx", office("word/", 2000))])

    def test_per_file_count_and_total_decoded_limits(self):
        cap = attachments.MAX_UPLOAD_FILE_BYTES
        blob = b"%PDF-" + b" " * (cap - 5)
        attachments.decode_dump_attachments([wire("a.pdf", blob), wire("b.pdf", blob)])
        for files in ([wire("big.pdf", blob + b"x")], [wire("a.pdf", b"%PDF-")] * 5,
                      [wire("a.pdf", blob), wire("b.pdf", blob), wire("c.pdf", b"%PDF-")]):
            with self.assertRaises(ValueError):
                attachments.decode_dump_attachments(files)

    def test_desktop_reader_accepts_documents_and_rejects_spoofs(self):
        with tempfile.TemporaryDirectory() as tmp:
            for ext, blob in [("pdf", b"%PDF-1.7\n"), ("docx", office("word/")),
                              ("xlsx", office("xl/")), ("pptx", office("ppt/")),
                              ("csv", b"label,value\na,1"), ("json", b'{"label":"a"}')]:
                path = Path(tmp) / ("report." + ext)
                for data, expected in ((blob, 0), (b"spoof", 3)) if ext in ("pdf", "docx", "xlsx", "pptx") else ((blob, 0),):
                    path.write_bytes(data)
                    result = subprocess.run([sys.executable, "-c", PY_READ_ATTACHMENT, str(path),
                                             str(attachments.MAX_UPLOAD_FILE_BYTES)], capture_output=True, text=True)
                    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)


class DocumentApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "desk.db"
        self.app = deck_pwa.DeckApp(db_path=self.db, token="document-test-token",
                                  dry_run_deliveries=True,
                                  config=steer_config.load_steer_config(use_starter_only=True))
        timer = patch("deck_pwa.threading.Timer")
        timer.start()
        self.addCleanup(timer.stop)
        self.owner = desk_d.LOCAL_OWNER
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(self.app))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def post(self, files):
        body = json.dumps({"text": "Review attached report", "owner": self.owner, "attachments": files}).encode()
        req = urllib.request.Request(self.base + "/api/dump", data=body,
                                     headers={"Authorization": "Bearer document-test-token", "Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=20) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def test_ten_mib_base64_post_stages_private_binary_without_inlining(self):
        blob = b"%PDF-" + b" " * (10 * 1024 * 1024 - 5)
        status, result = self.post([wire("report.pdf", blob)])
        self.assertEqual(status, 200, result)
        paths = list((self.db.parent / "uploads").glob("*/*.pdf"))
        self.assertEqual(len(paths), 1)
        self.assertEqual(paths[0].read_bytes(), blob)
        self.assertEqual(stat.S_IMODE(paths[0].stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(paths[0].parent.stat().st_mode), 0o700)
        d = desk_d.DeskDaemon(self.db)
        try:
            bodies = [row[0] for row in d.conn.execute("SELECT body FROM items")]
            self.assertTrue(any("report.pdf" in body for body in bodies))
            self.assertTrue(all("%PDF-" not in body for body in bodies))
        finally:
            d.close()

    def test_four_files_at_twenty_mib_total_fit_the_http_request_budget(self):
        blob = b"%PDF-" + b" " * (5 * 1024 * 1024 - 5)
        status, result = self.post([wire(f"report-{n}.pdf", blob) for n in range(4)])
        self.assertEqual(status, 200, result)
        self.assertEqual(len(list((self.db.parent / "uploads").glob("*/*.pdf"))), 4)

    def test_full_csv_json_secrets_and_credential_urls_are_held_before_staging(self):
        for ext in ("csv", "json"):
            for secret in ('password=example-secret-value', 'https://example.com/?token=example-secret-value'):
                status, result = self.post([wire("data." + ext, ("ordinary row\n" * 1200 + secret).encode())])
                self.assertEqual(status, 200, result)
                self.assertEqual(result.get("route_method"), "credential_hold", result)
                self.assertFalse((self.db.parent / "uploads").exists())

    def test_business_delivery_metadata_preserves_binary_and_size(self):
        owner = next(o for o in desk_d.OWNERS if o != desk_d.LOCAL_OWNER)
        blob = office("word/")
        self.app.dry_run_deliveries = False
        self.app.file_sender = lambda *args: []
        with patch.object(desk_d.DeskDaemon, "drain_deliveries", return_value=[]):
            result = self.app.submit_dump("Review report", [wire("report.docx", blob)], owner=owner, delay_seconds=30)
        d = desk_d.DeskDaemon(self.db)
        try:
            rows = d.list_attachment_deliveries()
            self.assertEqual(len(rows), 1, result)
            row = rows[0]
            self.assertEqual(row["owner"], owner)
            self.assertEqual(row["file_size"], len(blob))
            self.assertEqual(row["file_sha256"], hashlib.sha256(blob).hexdigest())
            self.assertEqual(row["file_name"], "report.docx")
            self.assertEqual(row["status"], "queued")
            self.assertEqual(Path(row["file_path"]).read_bytes(), blob)
            d.conn.execute("UPDATE attachment_deliveries SET next_attempt_at = NULL WHERE id = ?", (row["id"],))
            d.conn.commit()
            received = []
            def sender(target_owner, target_agent, files):
                received.append((target_owner, target_agent, files))
                return [{"status": "notified", "stored_ok": True, "notified_ok": True,
                         "duplicate": False, "gate_file_id": "document-receipt"}]
            self.app.file_sender = sender
            receipt = self.app._run_claimed_attachment_send(row)
            self.assertEqual(receipt["status"], "notified")
            self.assertEqual(received[0][0], owner)
            self.assertEqual(received[0][1], row["target_agent"])
            self.assertEqual(Path(received[0][2][0]["path"]).read_bytes(), blob)
            self.assertEqual(d.list_attachment_deliveries()[0]["gate_file_id"], "document-receipt")
        finally:
            d.close()

    def test_single_user_non_local_owner_sends_local_paths_and_skips_gate_copy(self):
        owner = next(o for o in desk_d.OWNERS if o != desk_d.LOCAL_OWNER)
        blob = office("word/")
        cfg = json.loads(json.dumps(self.app.config))
        cfg.setdefault("runtime", {})["single_user"] = True
        self.app.config = cfg
        self.app.dry_run_deliveries = False
        called = []
        self.app.file_sender = lambda *args: called.append(args) or []

        with patch.object(desk_d.DeskDaemon, "drain_deliveries", return_value=[]):
            dump_res = self.app.submit_dump("Check photo", [wire("photo.docx", blob)], owner=owner, delay_seconds=0)
        self.assertEqual(called, [])
        d = desk_d.DeskDaemon(self.db, config=cfg)
        try:
            self.assertEqual(d.list_attachment_deliveries(), [])
            prompts = [
                r["prompt_text"]
                for r in d.conn.execute("SELECT prompt_text FROM deliveries WHERE owner = ?", (owner,)).fetchall()
            ]
            self.assertTrue(prompts, dump_res)
            self.assertTrue(any("Local attached files:" in p and "photo.docx" in p for p in prompts), prompts)

            # Decision steer reply with attachment to the same single-user non-local owner
            card = d.create_item(owner=owner, subject="Need screenshot", body="Send screenshot", kind="question")
            code = card["code"]
        finally:
            d.close()

        with patch.object(desk_d.DeskDaemon, "drain_deliveries", return_value=[]):
            self.app.decide(code, "steer", "Here it is", attachments=[wire("reply.docx", blob)], delay_seconds=0)
        self.assertEqual(called, [])
        d = desk_d.DeskDaemon(self.db, config=cfg)
        try:
            self.assertEqual(d.list_attachment_deliveries(), [])
            prompts = [
                r["prompt_text"]
                for r in d.conn.execute("SELECT prompt_text FROM deliveries WHERE owner = ?", (owner,)).fetchall()
            ]
            self.assertTrue(any("Local attached files:" in p and "reply.docx" in p for p in prompts), prompts)
        finally:
            d.close()

    def test_single_user_followup_unverifiable_target_rejects_before_staging_or_queueing(self):
        owner = next(o for o in desk_d.OWNERS if o != desk_d.LOCAL_OWNER)
        blob = office("word/")
        cfg = json.loads(json.dumps(self.app.config))
        cfg.setdefault("runtime", {})["single_user"] = True
        self.app.config = cfg
        self.app.dry_run_deliveries = False
        self.app.transport = desk_d.HCTransport(single_user=True, local_owner=desk_d.LOCAL_OWNER)
        self.app.file_sender = lambda *args: []

        d = desk_d.DeskDaemon(self.db, transport=self.app.transport, config=cfg)
        try:
            card = d.create_item(
                owner=owner,
                subject="Follow-up target check",
                body="Waiting on attachment",
                kind="question",
                target_agent=f"{owner}-missing-role",
            )
            parent_code = card["code"]
            before_items = d.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            before_deliv = d.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0]
            before_att = d.conn.execute("SELECT COUNT(*) FROM attachment_deliveries").fetchone()[0]
        finally:
            d.close()

        with patch.object(
            desk_d.HCTransport,
            "_lookup_local_term",
            return_value=(None, ("error", "terminal not found")),
        ):
            with self.assertRaisesRegex(ValueError, "could not verify the follow-up's local role for attachments"):
                self.app.submit_dump(
                    "Adding doc",
                    [wire("unverified.docx", blob)],
                    parent_code=parent_code,
                    delay_seconds=0,
                )

        self.assertFalse((self.db.parent / "uploads").exists())
        d = desk_d.DeskDaemon(self.db, transport=self.app.transport, config=cfg)
        try:
            self.assertEqual(d.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], before_items)
            self.assertEqual(d.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], before_deliv)
            self.assertEqual(d.conn.execute("SELECT COUNT(*) FROM attachment_deliveries").fetchone()[0], before_att)
        finally:
            d.close()

    def test_document_serving_forces_download_even_when_registered_as_media(self):
        doc = self.db.parent / "report.pdf"
        doc.write_bytes(b"%PDF-1.7\n")
        with patch.object(self.app, "media_file", return_value=doc):
            for headers, expected in (({}, 200), ({"Range": "bytes=0-4"}, 206)):
                req = urllib.request.Request(self.base + "/media/1", headers={"Authorization": "Bearer document-test-token", **headers})
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req) as response:
                    self.assertEqual(response.status, expected)
                    self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                    self.assertEqual(response.headers["Content-Disposition"], "attachment")
                    self.assertEqual(response.headers["Content-Type"], "application/octet-stream")

    def test_non_utf8_and_nul_text_attachments_rejected_before_staging(self):
        import deck_attachments
        utf16_secret = "password=secret-value".encode("utf-16")
        for name, raw in (
            ("data.csv", utf16_secret),
            ("data.json", b"\xff\xfe" + b'{"k":"v"}'),
            ("data.csv", b"a,b\x00c,d"),
            ("notes.md", b"\x80\x81invalid"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "UTF-8"):
                deck_attachments.decode_dump_attachments([wire(name, raw)])

    def test_office_unsafe_paths_and_local_central_header_mismatches_rejected(self):
        import deck_attachments
        import struct

        def make_zip(entries):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                for info, content in entries:
                    zf.writestr(info, content)
            return bytearray(buf.getvalue())

        # 1. Traversal / absolute / backslash / symlink member paths rejected.
        for bad_name in ("../evil.xml", "/abs/evil.xml", "word\\evil.xml", "C:evil.xml"):
            raw = bytes(make_zip([("[Content_Types].xml", "<t/>"), ("word/document.xml", "<d/>"), (bad_name, "x")]))
            with self.subTest(bad_name=bad_name), self.assertRaises(ValueError):
                deck_attachments.validate_document(".docx", raw)
        sym = zipfile.ZipInfo("word/link.xml")
        sym.external_attr = 0o120777 << 16
        raw_sym = bytes(make_zip([("[Content_Types].xml", "<t/>"), ("word/document.xml", "<d/>"), (sym, "target")]))
        with self.assertRaises(ValueError):
            deck_attachments.validate_document(".docx", raw_sym)

        # 2. Local vs central header flag mismatch, local filename mismatch, and out-of-bounds extra length rejected.
        base = make_zip([("[Content_Types].xml", "<t/>"), ("word/document.xml", "<d/>")])
        # Tamper local flag_bits (offset 6..8)
        bad_flags = bytearray(base)
        bad_flags[6] ^= 0x02
        with self.assertRaises(ValueError):
            deck_attachments.validate_document(".docx", bytes(bad_flags))
        # Tamper local filename byte (offset 30)
        bad_name_bytes = bytearray(base)
        bad_name_bytes[30] = ord("X")
        with self.assertRaises(ValueError):
            deck_attachments.validate_document(".docx", bytes(bad_name_bytes))
        # Tamper local extra_len (offset 28..30) past start_dir
        bad_extra = bytearray(base)
        struct.pack_into("<H", bad_extra, 28, 60000)
        with self.assertRaises(ValueError):
            deck_attachments.validate_document(".docx", bytes(bad_extra))
