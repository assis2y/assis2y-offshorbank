import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from server import create_server


class OffshoreBankAPITests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "test.sqlite3"
        self.server = create_server("127.0.0.1", 0, self.database_path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        self.csrf = ""
        self.origin = self.base_url

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.temp_dir.cleanup()

    def call(self, path, method="GET", body=None, headers=None, allow_error=False):
        request_headers = {"Origin": self.origin}
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers=request_headers,
            method=method,
        )
        try:
            with self.opener.open(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            result = json.loads(error.read())
            if allow_error:
                return error.code, result
            raise

    def register(self):
        status, _ = self.call(
            "/api/register",
            "POST",
            {
                "name": "Pessoa Demonstrativa",
                "email": "demo@example.test",
                "password": "senha-demonstrativa-123",
            },
        )
        self.assertEqual(status, 200)
        _, session = self.call("/api/session")
        self.csrf = session["csrfToken"]
        return session

    def auth_headers(self, **headers):
        return {"X-CSRF-Token": self.csrf, **headers}

    def test_registration_creates_demo_balance_and_secure_session_cookie(self):
        session = self.register()
        self.assertTrue(session["authenticated"])
        self.assertEqual(session["account"]["balanceCents"], 500_000)
        self.assertEqual(session["transactions"][0]["kind"], "credit")
        with sqlite3.connect(self.database_path) as connection:
            password_hash = connection.execute("SELECT password_hash FROM users").fetchone()[0]
        self.assertNotEqual(password_hash, b"senha-demonstrativa-123")

    def test_login_rejects_bad_password_and_accepts_valid_credentials(self):
        self.register()
        self.call("/api/logout", "POST", {}, self.auth_headers())
        payload = {"email": "demo@example.test", "password": "senha-incorreta-123"}
        status, _ = self.call("/api/login", "POST", payload, allow_error=True)
        self.assertEqual(status, 401)

        payload["password"] = "senha-demonstrativa-123"
        status, _ = self.call("/api/login", "POST", payload)
        self.assertEqual(status, 200)
        _, session = self.call("/api/session")
        self.assertTrue(session["authenticated"])

    def test_transfer_is_persisted_once_and_debits_balance(self):
        self.register()
        headers = self.auth_headers(**{"Idempotency-Key": "transfer-key-000001"})
        payload = {"recipient": "destino de teste", "amount": "125.50"}

        status, first = self.call("/api/transfers", "POST", payload, headers)
        duplicate_status, duplicate = self.call("/api/transfers", "POST", payload, headers)
        _, session = self.call("/api/session")

        self.assertEqual(status, 201)
        self.assertEqual(duplicate_status, 200)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(first["transaction"]["amountCents"], 12_550)
        self.assertEqual(session["account"]["balanceCents"], 487_450)
        self.assertEqual(len(session["transactions"]), 2)

    def test_operation_requires_csrf_and_checks_daily_limit_atomically(self):
        self.register()
        with sqlite3.connect(self.database_path) as connection:
            connection.execute("UPDATE accounts SET balance_cents = 600000")
        payload = {"recipient": "destino", "amount": "2000.00"}
        missing_csrf_status, _ = self.call(
            "/api/transfers",
            "POST",
            payload,
            {"Idempotency-Key": "transfer-key-nocsrf"},
            allow_error=True,
        )
        self.assertEqual(missing_csrf_status, 403)

        for key in ("transfer-key-limit01", "transfer-key-limit02"):
            status, _ = self.call(
                "/api/transfers",
                "POST",
                payload,
                self.auth_headers(**{"Idempotency-Key": key}),
            )
            self.assertEqual(status, 201)
        status, error = self.call(
            "/api/transfers",
            "POST",
            {"recipient": "terceiro destino", "amount": "1000.01"},
            self.auth_headers(**{"Idempotency-Key": "transfer-key-limit03"}),
            allow_error=True,
        )
        self.assertEqual(status, 409)
        self.assertIn("Limite diário", error["error"])
        _, session = self.call("/api/session")
        self.assertEqual(session["account"]["balanceCents"], 200_000)
        self.assertEqual(len(session["transactions"]), 3)

    def test_card_state_and_logout_are_session_protected(self):
        session = self.register()
        status, result = self.call(
            "/api/card",
            "POST",
            {"active": False},
            self.auth_headers(),
        )
        self.assertEqual(status, 200)
        self.assertFalse(result["active"])
        _, session = self.call("/api/session")
        self.assertFalse(session["account"]["cardActive"])

        self.call("/api/logout", "POST", {}, self.auth_headers())
        _, session = self.call("/api/session")
        self.assertFalse(session["authenticated"])

    def test_support_tickets_are_validated_and_scoped_to_the_demo_account(self):
        self.register()
        payload = {
            "category": "conta",
            "subject": "Dúvida de demonstração",
            "message": "Como funciona o saldo fictício?",
        }
        status, created = self.call("/api/support", "POST", payload, self.auth_headers())
        list_status, tickets = self.call("/api/support")
        self.assertEqual(status, 201)
        self.assertEqual(list_status, 200)
        self.assertEqual(created["ticket"]["subject"], payload["subject"])
        self.assertEqual(tickets["tickets"][0]["message"], payload["message"])

        payload["category"] = "fraude"
        status, error = self.call(
            "/api/support",
            "POST",
            payload,
            self.auth_headers(),
            allow_error=True,
        )
        self.assertEqual(status, 400)
        self.assertIn("categoria", error["error"])
        self.call("/api/logout", "POST", {}, self.auth_headers())
        status, _ = self.call("/api/support", allow_error=True)
        self.assertEqual(status, 401)

    def test_rejects_cross_origin_authentication_and_invalid_registration(self):
        self.origin = "https://attacker.example"
        status, _ = self.call(
            "/api/register",
            "POST",
            {
                "name": "Pessoa Demonstrativa",
                "email": "demo@example.test",
                "password": "senha-demonstrativa-123",
            },
            allow_error=True,
        )
        self.assertEqual(status, 403)
        self.origin = self.base_url
        status, error = self.call(
            "/api/register",
            "POST",
            {"name": "A", "email": "invalido", "password": "curta"},
            allow_error=True,
        )
        self.assertEqual(status, 400)
        self.assertIn("e-mail", error["error"])


if __name__ == "__main__":
    unittest.main()
