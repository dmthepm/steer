#!/usr/bin/env python3
"""HS267: Precision credential_like filter tests + desk_d/steer_cli parity & intake regression."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import steer_cli
import steer_validate


class CredentialFilterTests(unittest.TestCase):
    def test_desk_d_and_steer_cli_share_one_screen_from_steer_validate(self) -> None:
        # One shared module, so the CLI and the daemon cannot drift (no parity copies to keep in step).
        for name in ("credential_like_with_urls", "screen_link_url", "LOCAL_PATH_RE", "CARD_CODE_RE", "MAX_OUTBOUND_TEXT"):
            self.assertIs(getattr(desk_d, name), getattr(steer_validate, name), name)
            self.assertIs(getattr(steer_cli, name), getattr(steer_validate, name), name)

    def test_allows_normal_english_prose_about_credentials(self) -> None:
        safe_prose = [
            "What do you think about using a password manager vs local .env files?",
            "How should we rotate our API key and access token setup across boxes?",
            "Biometric prompt gates local .env mount without exposing raw values.",
            "We enabled TOTP and stored recovery codes in the vault.",
            "OP_SERVICE_ACCOUNT_TOKEN is stripped before launching the child CLI.",
            "Can we switch from a private key on disk to a scoped service account token?",
            "Is our refresh token flow or auth token rotation documented?",
            "ops: check the 2fa code prompt design on login",
            'We renamed the "password" field and "api_key" setting in the docs.',
            '{"password": ""}',
            '{"password": "", "note": "hello"}',
            '{"password": "   ", "note": "hello"}',
            "{'passwd': '', 'note': 'ok'}",
            "`password`: ``, `note`: `hello`",
            '{"api_key": "", "note": "ordinary field"}',
            '{"api_key": "   "}',
            '{"STRIPE_SECRET_KEY": "", "note": "hello"}',
            "password=\nnext_line=ok",
            "Check your password:\nOption A or Option B?",
        ]
        for text in safe_prose:
            self.assertIsNone(desk_d.credential_like_with_urls(text), f"desk_d false-blocked: {text!r}")
            self.assertIsNone(steer_cli.credential_like_with_urls(text), f"steer_cli false-blocked: {text!r}")

    def test_blocks_real_secret_values_prefixes_assignments_and_codes(self) -> None:
        secrets_samples = [
            # Explicit short and quoted password assignments
            "password=1",
            "password=abc",
            "password: x",
            'password="a b"',
            "passwd='123'",
            'passphrase: "my short phrase"',
            "password=hunter2",
            "Password: MySecret99!",
            # Quoted JSON / YAML / TOML config keys
            '{"password": "abc"}',
            '{"password": "a"}',
            '{"password": "  a b  ", "note": "hello"}',
            "{'passwd': 'x'}",
            '{"passphrase": "short phrase"}',
            "`password`: `abc`",
            '{"api_key": "abc"}',
            '{"secret_key": "xyz"}',
            '{"client_secret": "s1"}',
            '{"db_password": "p1"}',
            '{"access_token": "tok_999"}',
            '{"STRIPE_SECRET_KEY": "abc123"}',
            '{"DB_PASSWORD": "123"}',
            '{"totp": "123456"}',
            '{"recovery_code": "ABCD-1234"}',
            # Unquoted key assignments and env vars
            "api_key=abc1234567",
            "API key: live_value_9988",
            "DB_PASS=abc",
            "ops: STRIPE_SECRET_KEY=foo12345bar",
            "export CF_API_TOKEN=abcd1234efgh",
            "OP_SERVICE_ACCOUNT_TOKEN=ops_eyJhbGciOiJSUzI1NiJ9_abcdef123456",
            # Known prefixes, tokens, PEM, DB URIs, OTP/2FA/TOTP codes
            "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
            "ops_aB3dE5gH7jK9mN1pQ3sT5vX7zA9cE1",
            "sk-ant-aB3dE5gH7jK9mN1pQ3sT5vX7",
            "sk_live_51AbCdEfGhIjKlMnOpQr",
            "whsec_aB3dE5gH7jK9mN1pQ3sT5vX7",
            "ghp_aB3dE5gH7jK9mN1pQ3sT5vX7zA9cE1gH3jK5",
            "re_aB3dE5gH7jK9mN1pQ3sT5vX7zA",
            "AKIAIOSFODNN7EXAMPLE",
            "-----BEGIN RSA PRIVATE KEY-----",
            "2fa code 482910",
            "otp code is 991827",
            "totp: 123456",
            "recovery code: ABCD-1234-EFGH",
            "postgres://admin:s3cr3tp4ss@db.example.com:5432/app",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV",
            "raw token aB3dE5gH7jK9mN1pQ3sT5vX7zA9cE1",
        ]
        for sample in secrets_samples:
            self.assertIsNotNone(desk_d.credential_like_with_urls(sample), f"desk_d missed secret: {sample!r}")
            self.assertIsNotNone(steer_cli.credential_like_with_urls(sample), f"steer_cli missed secret: {sample!r}")

    def test_pwa_and_inbound_intake_hold_secrets_and_allow_prose(self) -> None:
        owner = next(iter(desk_d.OWNERS))
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                # 1. Safe English prose and empty password + adjacent JSON note route cleanly without hold
                safe_intakes = [
                    f"{owner}: should we use a password manager instead of local .env files and TOTP recovery codes?",
                    f'{owner}: {{"password": "", "note": "hello"}}',
                    f'{owner}: {{"STRIPE_SECRET_KEY": "   ", "note": "ok"}}',
                ]
                for idx, prose in enumerate(safe_intakes, start=10):
                    ok_res = d.submit_pwa_dump(text=prose, owner=owner)
                    self.assertNotEqual(ok_res.get("status"), "held", f"submit_pwa_dump false-held: {prose!r}")
                    row_ok = d.conn.execute("SELECT status, text FROM inbound WHERE rowid = ?", (ok_res["rowid"],)).fetchone()
                    self.assertIsNotNone(row_ok)
                    self.assertNotEqual(row_ok["status"], "held")
                    self.assertEqual(row_ok["text"], prose)

                    in_res = d.ingest_inbound(rowid=idx, guid=f"safe-guid-{idx}", sender="operator", text=prose)
                    self.assertNotEqual(in_res.get("status"), "held", f"ingest_inbound false-held: {prose!r}")
                    row_in = d.conn.execute("SELECT status, text FROM inbound WHERE rowid = ?", (idx,)).fetchone()
                    self.assertNotEqual(row_in["status"], "held")
                    self.assertEqual(row_in["text"], prose)

                # 2. Quoted JSON keys and explicit short/quoted passwords are held & redacted on PWA intake
                held_cases = [
                    f'{owner}: {{"password": "abc"}}',
                    f'{owner}: {{"api_key": "xyz"}}',
                    f'{owner}: {{"STRIPE_SECRET_KEY": "foo1"}}',
                    f"{owner}: password=123",
                    f'{owner}: password="a b"',
                ]
                for payload in held_cases:
                    res = d.submit_pwa_dump(text=payload, owner=owner)
                    self.assertEqual(res.get("status"), "held", f"submit_pwa_dump failed to hold: {payload!r}")
                    self.assertEqual(res.get("route_method"), "credential_hold")
                    row = d.conn.execute("SELECT status, text FROM inbound WHERE rowid = ?", (res["rowid"],)).fetchone()
                    self.assertEqual(row["status"], "held")
                    self.assertEqual(row["text"], "[held: potential credential redacted]")

                # 3. Legacy/inbound intake holds quoted JSON and short password before persisting raw text
                for idx, payload in enumerate((f'{owner}: {{"password": "x"}}', f"{owner}: password=abc"), start=100):
                    res = d.ingest_inbound(rowid=idx, guid=f"guid-{idx}", sender="operator", text=payload)
                    self.assertEqual(res.get("status"), "held", f"ingest_inbound failed to hold: {payload!r}")
                    self.assertEqual(res.get("route_method"), "credential_hold")
                    row = d.conn.execute("SELECT status, text FROM inbound WHERE rowid = ?", (idx,)).fetchone()
                    self.assertEqual(row["status"], "held")
                    self.assertEqual(row["text"], "[held: potential credential redacted]")
            finally:
                d.close()

    def test_steer_cli_preflight_parity_on_quoted_json_and_short_password(self) -> None:
        safe_cards = [
            {
                "kind": "notice",
                "subject": "Vault architecture update",
                "body": "Password manager setup replaces local .env files across machines.",
                "context": "## Plan\n- Store TOTP and recovery codes in the vault.",
            },
            {
                "kind": "notice",
                "subject": "Empty template stub",
                "body": '{"password": "", "note": "hello"}',
                "context": '{"STRIPE_SECRET_KEY": "  ", "note": "ok"}',
            },
        ]
        for safe_card in safe_cards:
            errs, _ = steer_cli.validate_card_payload(safe_card)
            self.assertEqual(errs, [], f"unexpected errors on safe card {safe_card!r}: {errs}")

        for bad_body in (
            '{"password": "abc"}',
            "password=123",
            'password="a b"',
            '{"api_key": "xyz"}',
            '{"STRIPE_SECRET_KEY": "foo1"}',
        ):
            bad_card = {"kind": "notice", "subject": "Update", "body": bad_body, "context": ""}
            errs, _ = steer_cli.validate_card_payload(bad_card)
            self.assertTrue(
                any(e.startswith("credential-detected (body):") for e in errs),
                f"validate_card_payload missed secret {bad_body!r}: errs={errs}",
            )


if __name__ == "__main__":
    unittest.main()
