import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import Header, HTTPException

from database import db_session

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PBKDF2_ITERATIONS = 210_000


def normalize_and_validate_email(email: str) -> str:
    cleaned = email.strip().lower()
    if not EMAIL_REGEX.match(cleaned):
        raise HTTPException(status_code=422, detail="Please enter a valid email address.")
    return cleaned


def validate_phone(phone: str) -> str:
    cleaned = phone.strip()
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 7 or len(digits) > 15:
        raise HTTPException(
            status_code=422,
            detail="Please enter a valid phone number (7 to 15 digits).",
        )
    return cleaned


def validate_password_strength(password: str) -> None:
    if len(password) < 8:
        raise HTTPException(
            status_code=422,
            detail="Password must be at least 8 characters long.",
        )
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise HTTPException(
            status_code=422,
            detail="Password must contain at least one letter and one number.",
        )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iter_str, salt_hex, hash_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, TypeError):
        return False

    derived = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(derived, expected)


def hash_token(raw_value: str) -> str:
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()


def create_user_session(
    conn: sqlite3.Connection,
    user_id: int,
    remember_me: bool = False,
) -> Dict[str, str]:
    raw_token = secrets.token_urlsafe(36)
    token_digest = hash_token(raw_token)
    now = datetime.now()
    ttl = timedelta(days=30) if remember_me else timedelta(days=1)
    expires_at = (now + ttl).isoformat(timespec="seconds")
    created_at = now.isoformat(timespec="seconds")

    conn.execute(
        """
        INSERT INTO user_sessions (user_id, token_hash, remember_me, expires_at, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, token_digest, 1 if remember_me else 0, expires_at, created_at),
    )
    return {"token": raw_token, "expires_at": expires_at}


def serialize_user(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "full_name": row["full_name"],
        "email": row["email"],
        "phone": row["phone"],
        "created_at": row["created_at"],
    }


def extract_bearer_token(authorization: Optional[str]) -> str:
    if not authorization:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Please sign in to continue.",
        )
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=401,
            detail="Invalid authorization header.",
        )
    return parts[1].strip()


def get_current_user(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    raw_token = extract_bearer_token(authorization)
    token_digest = hash_token(raw_token)
    now_iso = datetime.now().isoformat(timespec="seconds")

    with db_session() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.full_name, u.email, u.phone, u.created_at, s.expires_at
            FROM user_sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (token_digest,),
        ).fetchone()

        if not row:
            raise HTTPException(
                status_code=401,
                detail="Session expired or invalid. Please sign in again.",
            )

        if row["expires_at"] <= now_iso:
            conn.execute("DELETE FROM user_sessions WHERE token_hash = ?", (token_digest,))
            raise HTTPException(
                status_code=401,
                detail="Session expired. Please sign in again.",
            )

        return serialize_user(row)
