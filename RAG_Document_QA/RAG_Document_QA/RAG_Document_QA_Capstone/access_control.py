"""Local user authentication, role management, and privacy-conscious RAG metrics."""

import hashlib
import hmac
import os
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"), override=True)

DEFAULT_APP_DB_PATH = Path(os.getenv("RAG_APP_DB_PATH", "data/enterprise_rag.sqlite3"))
DEFAULT_TENANT_ID = os.getenv("RAG_TENANT_ID", "default")
ROLES = ("admin", "hr", "finance", "legal", "engineering", "manager", "employee")
PASSWORD_ITERATIONS = 310_000


@contextmanager
def _connect(db_path: Path) -> Generator[sqlite3.Connection, None, None]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _hash_password(password: str, salt: bytes | None = None) -> str:
    if len(password) < 12:
        raise ValueError("Passwords must contain at least 12 characters.")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return f"{PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def _verify_password(password: str, encoded_hash: str) -> bool:
    try:
        iterations, salt_hex, digest_hex = encoded_hash.split("$", 2)
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iterations),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def initialize_database(
    db_path: Path = DEFAULT_APP_DB_PATH,
    tenant_id: str = DEFAULT_TENANT_ID,
    admin_email: str | None = None,
    admin_password: str | None = None,
) -> None:
    """Create the local schema and optionally provision the first administrator."""
    if bool(admin_email) != bool(admin_password):
        raise ValueError("Set both RAG_ADMIN_EMAIL and RAG_ADMIN_PASSWORD.")

    with _connect(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                email TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                tenant_id TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(email, tenant_id)
            );
            CREATE INDEX IF NOT EXISTS users_tenant_role
                ON users(tenant_id, role, active);
            CREATE TABLE IF NOT EXISTS query_metrics (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                tenant_id TEXT NOT NULL,
                role TEXT NOT NULL,
                retrieval_ms REAL NOT NULL,
                generation_ms REAL NOT NULL,
                total_ms REAL NOT NULL,
                retrieved_chunks INTEGER NOT NULL,
                source_count INTEGER NOT NULL,
                answer_chars INTEGER NOT NULL,
                abstained INTEGER NOT NULL,
                guardrail_blocked INTEGER NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS query_metrics_tenant_created
                ON query_metrics(tenant_id, created_at);
            CREATE TABLE IF NOT EXISTS feedback (
                metric_id INTEGER NOT NULL REFERENCES query_metrics(id),
                user_id INTEGER NOT NULL REFERENCES users(id),
                rating INTEGER NOT NULL CHECK (rating IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(metric_id, user_id)
            );
            """
        )
        admin_count = connection.execute(
            "SELECT COUNT(*) FROM users WHERE tenant_id = ? AND role = 'admin'",
            (tenant_id,),
        ).fetchone()[0]
        if not admin_count and admin_email and admin_password:
            connection.execute(
                """
                INSERT INTO users(email, password_hash, role, tenant_id)
                VALUES (?, ?, 'admin', ?)
                """,
                (admin_email.strip().lower(), _hash_password(admin_password), tenant_id),
            )


def authenticate_user(
    email: str,
    password: str,
    db_path: Path = DEFAULT_APP_DB_PATH,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, Any] | None:
    """Return a verified user identity or None without revealing which field failed."""
    with _connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT id, email, password_hash, role, tenant_id
            FROM users
            WHERE email = ? AND tenant_id = ? AND active = 1
            """,
            (email.strip().lower(), tenant_id),
        ).fetchone()
    if row is None or not _verify_password(password, row["password_hash"]):
        return None
    return {
        "id": row["id"],
        "email": row["email"],
        "role": row["role"],
        "tenant_id": row["tenant_id"],
    }


def create_user(
    email: str,
    password: str,
    role: str,
    actor_role: str,
    db_path: Path = DEFAULT_APP_DB_PATH,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> None:
    """Create a user only when requested by an administrator."""
    if actor_role != "admin":
        raise PermissionError("Only administrators can provision users.")
    normalized_email = email.strip().lower()
    if not normalized_email or "@" not in normalized_email:
        raise ValueError("Enter a valid email address.")
    if role not in ROLES:
        raise ValueError("Choose a supported role.")
    password_hash = _hash_password(password)
    try:
        with _connect(db_path) as connection:
            connection.execute(
                """
                INSERT INTO users(email, password_hash, role, tenant_id)
                VALUES (?, ?, ?, ?)
                """,
                (normalized_email, password_hash, role, tenant_id),
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("A user with that email already exists.") from exc


def log_query_metrics(
    user: dict[str, Any],
    metrics: dict[str, Any],
    db_path: Path = DEFAULT_APP_DB_PATH,
) -> int:
    """Persist timings and quality signals without storing questions or answers."""
    with _connect(db_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO query_metrics(
                user_id, tenant_id, role, retrieval_ms, generation_ms, total_ms,
                retrieved_chunks, source_count, answer_chars, abstained,
                guardrail_blocked, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user["id"],
                user["tenant_id"],
                user["role"],
                metrics.get("retrieval_ms", 0.0),
                metrics.get("generation_ms", 0.0),
                metrics.get("total_ms", 0.0),
                metrics.get("retrieved_chunks", 0),
                metrics.get("source_count", 0),
                metrics.get("answer_chars", 0),
                int(bool(metrics.get("abstained", False))),
                int(bool(metrics.get("guardrail_blocked", False))),
                metrics.get("status", "success"),
            ),
        )
        return int(cursor.lastrowid)


def record_feedback(
    metric_id: int,
    user_id: int,
    rating: int,
    db_path: Path = DEFAULT_APP_DB_PATH,
) -> None:
    """Record the requesting user's binary answer-quality feedback."""
    if rating not in (0, 1):
        raise ValueError("Feedback rating must be 0 or 1.")
    with _connect(db_path) as connection:
        owns_metric = connection.execute(
            "SELECT 1 FROM query_metrics WHERE id = ? AND user_id = ?",
            (metric_id, user_id),
        ).fetchone()
        if owns_metric is None:
            raise PermissionError("Feedback can only be recorded for your own query.")
        connection.execute(
            "INSERT OR REPLACE INTO feedback(metric_id, user_id, rating) VALUES (?, ?, ?)",
            (metric_id, user_id, rating),
        )


def get_admin_metrics(
    actor_role: str,
    tenant_id: str = DEFAULT_TENANT_ID,
    db_path: Path = DEFAULT_APP_DB_PATH,
) -> dict[str, Any]:
    """Return tenant-level aggregates and recent events to administrators only."""
    if actor_role != "admin":
        raise PermissionError("Only administrators can view evaluation metrics.")
    with _connect(db_path) as connection:
        summary = connection.execute(
            """
            SELECT COUNT(*) AS query_count,
                   ROUND(AVG(total_ms), 2) AS avg_total_ms,
                   ROUND(AVG(retrieval_ms), 2) AS avg_retrieval_ms,
                   SUM(abstained) AS abstentions,
                   SUM(guardrail_blocked) AS blocked_queries
            FROM query_metrics WHERE tenant_id = ?
            """,
            (tenant_id,),
        ).fetchone()
        feedback = connection.execute(
            """
            SELECT COUNT(*) AS feedback_count, ROUND(AVG(f.rating), 3) AS avg_rating
            FROM feedback f
            JOIN query_metrics m ON m.id = f.metric_id
            WHERE m.tenant_id = ?
            """,
            (tenant_id,),
        ).fetchone()
        recent = connection.execute(
            """
            SELECT m.created_at, u.email, m.role, m.total_ms, m.retrieved_chunks,
                   m.source_count, m.abstained, m.guardrail_blocked, m.status,
                   f.rating
            FROM query_metrics m
            JOIN users u ON u.id = m.user_id
            LEFT JOIN feedback f ON f.metric_id = m.id
            WHERE m.tenant_id = ?
            ORDER BY m.id DESC LIMIT 50
            """,
            (tenant_id,),
        ).fetchall()
    return {
        "summary": dict(summary),
        "feedback": dict(feedback),
        "recent": [dict(row) for row in recent],
    }
