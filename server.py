#!/usr/bin/env python3
"""Local-only demonstration banking app; it never connects to payment rails."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
DATABASE = Path(os.environ.get("OFFSHOREBANK_DB", ROOT / "data" / "offshorebank.sqlite3"))
SESSION_COOKIE = "offshorebank_session"
SESSION_SECONDS = 12 * 60 * 60
PASSWORD_ITERATIONS = 310_000
INITIAL_BALANCE_CENTS = 500_000
DAILY_LIMIT_CENTS = 500_000
MAX_OPERATION_CENTS = 250_000
MAX_BODY_BYTES = 16_384
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")
AUTH_RATE_WINDOW_SECONDS = 60
AUTH_RATE_LIMIT = 10
AUTH_ATTEMPTS = defaultdict(deque)
AUTH_ATTEMPTS_LOCK = threading.Lock()


@contextmanager
def connect_database(path=DATABASE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize_database(path=DATABASE):
    with connect_database(path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash BLOB NOT NULL,
                password_salt BLOB NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
                account_number TEXT NOT NULL UNIQUE,
                balance_cents INTEGER NOT NULL CHECK(balance_cents >= 0),
                card_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK(kind IN ('credit', 'transfer', 'payment', 'recharge')),
                description TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
                direction TEXT NOT NULL CHECK(direction IN ('in', 'out')),
                created_at TEXT NOT NULL,
                idempotency_key TEXT,
                UNIQUE(account_id, idempotency_key)
            );
            CREATE INDEX IF NOT EXISTS transactions_account_created
                ON transactions(account_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash BLOB PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                csrf_token TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS support_tickets (
                id INTEGER PRIMARY KEY,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                category TEXT NOT NULL CHECK(category IN ('conta', 'cartao', 'pagamento', 'outro')),
                subject TEXT NOT NULL,
                message TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'aberto' CHECK(status = 'aberto'),
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS support_tickets_account_created
                ON support_tickets(account_id, created_at DESC);
            """
        )
        connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),))


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return digest, salt


def cents_from_value(value):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ValueError("Informe um valor válido.")
    try:
        amount = Decimal(str(value))
        cents = amount * 100
        if not amount.is_finite() or cents != cents.to_integral_value():
            raise ValueError("Informe o valor com no máximo duas casas decimais.")
        return int(cents)
    except InvalidOperation as error:
        raise ValueError("Informe um valor válido.") from error


def iso_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def public_transaction(row):
    return {
        "id": row["id"],
        "kind": row["kind"],
        "description": row["description"],
        "amountCents": row["amount_cents"],
        "direction": row["direction"],
        "createdAt": row["created_at"],
    }


class AppHandler(BaseHTTPRequestHandler):
    database_path = DATABASE
    server_version = "OffshoreBankDemo/1.0"
    sys_version = ""

    def log_message(self, format_string, *args):
        return

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'",
        )
        super().end_headers()

    def send_json(self, status, payload, headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, status, message):
        self.send_json(status, {"error": message})

    def read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Envie os dados em formato JSON.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Tamanho da requisição inválido.") from error
        if length < 1 or length > MAX_BODY_BYTES:
            raise ValueError("Requisição vazia ou maior que o limite permitido.")
        try:
            payload = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("JSON inválido.") from error
        if not isinstance(payload, dict):
            raise ValueError("O corpo da requisição deve ser um objeto JSON.")
        return payload

    def get_session(self, connection):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            token = cookie[SESSION_COOKIE].value
        except (CookieError, KeyError):
            return None
        token_hash = hashlib.sha256(token.encode("ascii", errors="ignore")).digest()
        row = connection.execute(
            """
            SELECT sessions.user_id, sessions.csrf_token, users.name, users.email,
                   accounts.id AS account_id, accounts.account_number,
                   accounts.balance_cents, accounts.card_active
            FROM sessions
            JOIN users ON users.id = sessions.user_id
            JOIN accounts ON accounts.user_id = users.id
            WHERE sessions.token_hash = ? AND sessions.expires_at > ?
            """,
            (token_hash, int(time.time())),
        ).fetchone()
        return (token_hash, row) if row else None

    def set_session_cookie(self, token, max_age):
        secure = "; Secure" if os.environ.get("OFFSHOREBANK_SECURE_COOKIE") == "1" else ""
        return (
            f"{SESSION_COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/; "
            f"Max-Age={max_age}{secure}"
        )

    def origin_is_allowed(self):
        origin = self.headers.get("Origin")
        if origin:
            parsed = urlparse(origin)
            expected_host = self.headers.get("Host", "")
            if parsed.netloc.lower() != expected_host.lower() or parsed.scheme not in ("http", "https"):
                self.send_error_json(HTTPStatus.FORBIDDEN, "Origem da requisição não permitida.")
                return False
        return True

    def check_origin_and_csrf(self, session):
        if not self.origin_is_allowed():
            return False
        if session is None:
            self.send_error_json(HTTPStatus.UNAUTHORIZED, "Entre na sua conta para continuar.")
            return False
        supplied = self.headers.get("X-CSRF-Token", "")
        if not hmac.compare_digest(supplied, session[1]["csrf_token"]):
            self.send_error_json(HTTPStatus.FORBIDDEN, "Token de segurança inválido. Atualize a página.")
            return False
        return True

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            self.handle_get_api(path)
        else:
            self.serve_static(path)

    def handle_get_api(self, path):
        with connect_database(self.database_path) as connection:
            session = self.get_session(connection)
            if path == "/api/session":
                if session is None:
                    self.send_json(HTTPStatus.OK, {"authenticated": False})
                    return
                row = session[1]
                transactions = connection.execute(
                    """
                    SELECT id, kind, description, amount_cents, direction, created_at
                    FROM transactions WHERE account_id = ?
                    ORDER BY created_at DESC, id DESC LIMIT 50
                    """,
                    (row["account_id"],),
                ).fetchall()
                today_total = connection.execute(
                    """
                    SELECT COALESCE(SUM(amount_cents), 0) FROM transactions
                    WHERE account_id = ? AND direction = 'out'
                    AND kind IN ('transfer', 'payment', 'recharge')
                    AND date(created_at) = date('now')
                    """,
                    (row["account_id"],),
                ).fetchone()[0]
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "authenticated": True,
                        "csrfToken": row["csrf_token"],
                        "user": {"name": row["name"], "email": row["email"]},
                        "account": {
                            "number": row["account_number"],
                            "balanceCents": row["balance_cents"],
                            "cardActive": bool(row["card_active"]),
                            "dailyLimitCents": DAILY_LIMIT_CENTS,
                            "dailyUsedCents": today_total,
                        },
                        "transactions": [public_transaction(item) for item in transactions],
                    },
                )
                return
            if path == "/api/support":
                if session is None:
                    self.send_error_json(HTTPStatus.UNAUTHORIZED, "Entre na sua conta para continuar.")
                    return
                tickets = connection.execute(
                    """
                    SELECT id, category, subject, message, status, created_at
                    FROM support_tickets WHERE account_id = ?
                    ORDER BY created_at DESC, id DESC LIMIT 20
                    """,
                    (session[1]["account_id"],),
                ).fetchall()
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "tickets": [
                            {
                                "id": ticket["id"],
                                "category": ticket["category"],
                                "subject": ticket["subject"],
                                "message": ticket["message"],
                                "status": ticket["status"],
                                "createdAt": ticket["created_at"],
                            }
                            for ticket in tickets
                        ]
                    },
                )
                return
            if path == "/api/health":
                self.send_json(HTTPStatus.OK, {"ok": True, "mode": "demo"})
                return
            self.send_error_json(HTTPStatus.NOT_FOUND, "Endpoint não encontrado.")

    def do_POST(self):
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            self.send_error_json(HTTPStatus.NOT_FOUND, "Endpoint não encontrado.")
            return
        if path in ("/api/register", "/api/login"):
            self.handle_auth(path)
            return
        with connect_database(self.database_path) as connection:
            session = self.get_session(connection)
            if not self.check_origin_and_csrf(session):
                return
            if path == "/api/logout":
                connection.execute("DELETE FROM sessions WHERE token_hash = ?", (session[0],))
                connection.commit()
                self.send_json(
                    HTTPStatus.OK,
                    {"ok": True},
                    {"Set-Cookie": self.set_session_cookie("", 0)},
                )
                return
            if path == "/api/transfers":
                self.handle_operation(connection, session[1], "transfer")
                return
            if path == "/api/payments":
                self.handle_operation(connection, session[1], "payment")
                return
            if path == "/api/recharges":
                self.handle_operation(connection, session[1], "recharge")
                return
            if path == "/api/card":
                self.handle_card(connection, session[1])
                return
            if path == "/api/support":
                self.handle_support_ticket(connection, session[1])
                return
            self.send_error_json(HTTPStatus.NOT_FOUND, "Endpoint não encontrado.")

    def handle_auth(self, path):
        if not self.origin_is_allowed():
            return
        now = time.monotonic()
        with AUTH_ATTEMPTS_LOCK:
            attempts = AUTH_ATTEMPTS[(self.client_address[0], path)]
            while attempts and now - attempts[0] >= AUTH_RATE_WINDOW_SECONDS:
                attempts.popleft()
            if len(attempts) >= AUTH_RATE_LIMIT:
                self.send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"error": "Muitas tentativas. Aguarde um minuto e tente novamente."},
                    {"Retry-After": str(AUTH_RATE_WINDOW_SECONDS)},
                )
                return
            attempts.append(now)
        try:
            payload = self.read_json()
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
            return
        email = payload.get("email", "")
        password = payload.get("password", "")
        name = payload.get("name", "")
        if not isinstance(email, str) or not EMAIL_RE.fullmatch(email.strip()):
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Informe um e-mail válido.")
            return
        email = email.strip().lower()
        if not isinstance(password, str) or len(password) < 12 or len(password) > 256:
            self.send_error_json(HTTPStatus.BAD_REQUEST, "A senha deve ter entre 12 e 256 caracteres.")
            return
        if path == "/api/register":
            if not isinstance(name, str) or not 2 <= len(name.strip()) <= 80:
                self.send_error_json(HTTPStatus.BAD_REQUEST, "Informe seu nome (2 a 80 caracteres).")
                return
        with connect_database(self.database_path) as connection:
            if path == "/api/register":
                salt = secrets.token_bytes(16)
                password_hash, _ = hash_password(password, salt)
                try:
                    with connection:
                        cursor = connection.execute(
                            "INSERT INTO users(name, email, password_hash, password_salt, created_at) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (name.strip(), email, password_hash, salt, iso_now()),
                        )
                        user_id = cursor.lastrowid
                        account_number = f"{secrets.randbelow(90000000) + 10000000}-{secrets.randbelow(9)}"
                        cursor = connection.execute(
                            "INSERT INTO accounts(user_id, account_number, balance_cents) VALUES (?, ?, ?)",
                            (user_id, account_number, INITIAL_BALANCE_CENTS),
                        )
                        connection.execute(
                            """
                            INSERT INTO transactions(account_id, kind, description, amount_cents, direction, created_at)
                            VALUES (?, 'credit', 'Crédito demonstrativo inicial', ?, 'in', ?)
                            """,
                            (cursor.lastrowid, INITIAL_BALANCE_CENTS, iso_now()),
                        )
                except sqlite3.IntegrityError:
                    duplicate = connection.execute(
                        "SELECT 1 FROM users WHERE email = ?", (email,)
                    ).fetchone()
                    if duplicate:
                        self.send_error_json(HTTPStatus.CONFLICT, "Já existe uma conta com esse e-mail.")
                    else:
                        self.send_error_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            "Não foi possível criar a conta demonstrativa. Tente novamente.",
                        )
                    return
            else:
                row = connection.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
                if row is None:
                    hash_password(password, b"\0" * 16)
                    self.send_error_json(HTTPStatus.UNAUTHORIZED, "E-mail ou senha incorretos.")
                    return
                actual_hash, _ = hash_password(password, row["password_salt"])
                if not hmac.compare_digest(actual_hash, row["password_hash"]):
                    self.send_error_json(HTTPStatus.UNAUTHORIZED, "E-mail ou senha incorretos.")
                    return
                user_id = row["id"]
            token = secrets.token_urlsafe(32)
            csrf_token = secrets.token_urlsafe(32)
            expires_at = int(time.time()) + SESSION_SECONDS
            token_hash = hashlib.sha256(token.encode("ascii")).digest()
            connection.execute(
                "INSERT INTO sessions(token_hash, user_id, csrf_token, expires_at) VALUES (?, ?, ?, ?)",
                (token_hash, user_id, csrf_token, expires_at),
            )
        self.send_json(
            HTTPStatus.OK,
            {"ok": True, "csrfToken": csrf_token},
            {"Set-Cookie": self.set_session_cookie(token, SESSION_SECONDS)},
        )

    def handle_operation(self, connection, account, kind):
        try:
            payload = self.read_json()
            recipient = payload.get("recipient", "")
            cents = cents_from_value(payload.get("amount"))
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
            return
        if not isinstance(recipient, str) or not 1 <= len(recipient.strip()) <= 120:
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Informe um destinatário válido.")
            return
        if not 1 <= cents <= MAX_OPERATION_CENTS:
            self.send_error_json(
                HTTPStatus.BAD_REQUEST,
                "O valor deve ser maior que zero e não pode ultrapassar R$ 2.500,00 por operação.",
            )
            return
        idempotency_key = self.headers.get("Idempotency-Key", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", idempotency_key):
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Chave de operação inválida. Tente novamente.")
            return
        descriptions = {
            "transfer": f"Transferência simulada para {recipient.strip()}",
            "payment": f"Pagamento simulado: {recipient.strip()}",
            "recharge": f"Recarga simulada: {recipient.strip()}",
        }
        try:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT id, kind, description, amount_cents, direction, created_at FROM transactions "
                "WHERE account_id = ? AND idempotency_key = ?",
                (account["account_id"], idempotency_key),
            ).fetchone()
            if previous:
                connection.rollback()
                self.send_json(HTTPStatus.OK, {"transaction": public_transaction(previous), "duplicate": True})
                return
            current = connection.execute(
                "SELECT balance_cents FROM accounts WHERE id = ?", (account["account_id"],)
            ).fetchone()
            daily_total = connection.execute(
                """
                SELECT COALESCE(SUM(amount_cents), 0) FROM transactions
                WHERE account_id = ? AND direction = 'out'
                AND kind IN ('transfer', 'payment', 'recharge')
                AND date(created_at) = date('now')
                """,
                (account["account_id"],),
            ).fetchone()[0]
            if current["balance_cents"] < cents:
                connection.rollback()
                self.send_error_json(HTTPStatus.CONFLICT, "Saldo demonstrativo insuficiente.")
                return
            if daily_total + cents > DAILY_LIMIT_CENTS:
                connection.rollback()
                self.send_error_json(HTTPStatus.CONFLICT, "Limite diário demonstrativo excedido.")
                return
            connection.execute(
                "UPDATE accounts SET balance_cents = balance_cents - ? WHERE id = ?",
                (cents, account["account_id"]),
            )
            cursor = connection.execute(
                """
                INSERT INTO transactions(
                    account_id, kind, description, amount_cents, direction, created_at, idempotency_key
                ) VALUES (?, ?, ?, ?, 'out', ?, ?)
                """,
                (
                    account["account_id"],
                    kind,
                    descriptions[kind],
                    cents,
                    iso_now(),
                    idempotency_key,
                ),
            )
            connection.commit()
        except sqlite3.Error:
            connection.rollback()
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "Não foi possível registrar a operação.")
            return
        row = connection.execute(
            "SELECT id, kind, description, amount_cents, direction, created_at FROM transactions WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
        self.send_json(HTTPStatus.CREATED, {"transaction": public_transaction(row)})

    def handle_card(self, connection, account):
        try:
            payload = self.read_json()
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
            return
        if not isinstance(payload.get("active"), bool):
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Estado do cartão inválido.")
            return
        connection.execute(
            "UPDATE accounts SET card_active = ? WHERE id = ?",
            (int(payload["active"]), account["account_id"]),
        )
        connection.commit()
        self.send_json(HTTPStatus.OK, {"active": payload["active"]})

    def handle_support_ticket(self, connection, account):
        try:
            payload = self.read_json()
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
            return
        category = payload.get("category")
        subject = payload.get("subject")
        message = payload.get("message")
        if category not in ("conta", "cartao", "pagamento", "outro"):
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Selecione uma categoria válida.")
            return
        if not isinstance(subject, str) or not 2 <= len(subject.strip()) <= 80:
            self.send_error_json(HTTPStatus.BAD_REQUEST, "O título deve ter entre 2 e 80 caracteres.")
            return
        if not isinstance(message, str) or not 10 <= len(message.strip()) <= 2000:
            self.send_error_json(HTTPStatus.BAD_REQUEST, "A mensagem deve ter entre 10 e 2.000 caracteres.")
            return
        today_count = connection.execute(
            "SELECT COUNT(*) FROM support_tickets WHERE account_id = ? AND date(created_at) = date('now')",
            (account["account_id"],),
        ).fetchone()[0]
        if today_count >= 5:
            self.send_error_json(HTTPStatus.TOO_MANY_REQUESTS, "Limite de 5 chamados demonstrativos por dia atingido.")
            return
        cursor = connection.execute(
            """
            INSERT INTO support_tickets(account_id, category, subject, message, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                account["account_id"],
                category,
                subject.strip(),
                message.strip(),
                iso_now(),
            ),
        )
        connection.commit()
        ticket = connection.execute(
            """
            SELECT id, category, subject, message, status, created_at
            FROM support_tickets WHERE id = ?
            """,
            (cursor.lastrowid,),
        ).fetchone()
        self.send_json(
            HTTPStatus.CREATED,
            {
                "ticket": {
                    "id": ticket["id"],
                    "category": ticket["category"],
                    "subject": ticket["subject"],
                    "message": ticket["message"],
                    "status": ticket["status"],
                    "createdAt": ticket["created_at"],
                }
            },
        )

    def serve_static(self, path):
        if path == "/":
            path = "/index.html"
        if path not in ("/index.html", "/styles.css", "/script.js"):
            self.send_error(HTTPStatus.NOT_FOUND, "Arquivo não encontrado.")
            return
        requested = ROOT / path.lstrip("/")
        content_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
        }
        body = requested.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_types.get(requested.suffix, "application/octet-stream"))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def create_server(host=None, port=None, database_path=DATABASE):
    initialize_database(database_path)
    handler = type("ConfiguredAppHandler", (AppHandler,), {"database_path": Path(database_path)})
    host = host if host is not None else os.environ.get("OFFSHOREBANK_HOST", "127.0.0.1")
    port = port if port is not None else int(os.environ.get("PORT", "4173"))
    return ThreadingHTTPServer((host, port), handler)


if __name__ == "__main__":
    server = create_server()
    print(f"OffshoreBank demo running at http://{server.server_address[0]}:{server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
    finally:
        server.server_close()
