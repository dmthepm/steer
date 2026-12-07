#!/usr/bin/env python3
"""HS267: Precision credential_like filter tests + desk_d/steer_cli parity."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import steer_cli


class CredentialFilterTests(unittest.TestCase):
    def test_regex_parity_between_desk_d_and_steer_cli(self) -> None:
        self.assertEqual(desk_d.CREDENTIAL_KEYWORD_RE.pattern, steer_cli.CREDENTIAL_KEYWORD_RE.pattern)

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
        ]
        for text in safe_prose:
            self.assertIsNone(desk_d.credential_like_with_urls(text), f"desk_d false-blocked: {text!r}")
            self.assertIsNone(steer_cli.credential_like_with_urls(text), f"steer_cli false-blocked: {text!r}")

    def test_blocks_real_secret_values_prefixes_assignments_and_codes(self) -> None:
        secrets_samples = [
            "password=hunter2",
            "Password: MySecret99!",
            "api_key=abc1234567",
            "API key: live_value_9988",
            "ops: STRIPE_SECRET_KEY=foo12345bar",
            "export CF_API_TOKEN=abcd1234efgh",
            "OP_SERVICE_ACCOUNT_TOKEN=ops_eyJhbGciOiJSUzI1NiJ9_abcdef123456",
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


if __name__ == "__main__":
    unittest.main()
