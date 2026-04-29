"""Authentication module — JWT encode/decode, password hashing, user management.

Provides:
  - create_access_token(username, role) -> str
  - decode_token(token) -> dict
  - hash_password(password) -> str
  - verify_password(password, hash) -> bool
  - seed_default_admin() -> None
  - authenticate(username, password) -> dict | None
"""

import hashlib
import hmac
import os
import time
from datetime import datetime, timezone

from config_loader import get_config

cfg = get_config()


# ============ Password Hashing (PBKDF2-SHA256) ============


def hash_password(password: str) -> str:
    """Hash a password with PBKDF2-SHA256 and a random salt.

    Returns a string: algorithm$iterations$salt$hash
    """
    algorithm = "pbkdf2_sha256"
    iterations = 260_000
    salt = os.urandom(32)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{algorithm}${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, hashed: str) -> bool:
    """Verify a password against a PBKDF2-SHA256 hash."""
    try:
        algorithm, iterations_str, salt_hex, hash_hex = hashed.split("$")
        iterations = int(iterations_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(dk, expected)
    except (ValueError, AttributeError):
        return False


# ============ JWT (manual, no external dependencies) ============


import base64
import json as _json


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    padding = 4 - len(s) % 4
    if padding != 4:
        s += "=" * padding
    return base64.urlsafe_b64decode(s)


def create_access_token(username: str, role: str) -> str:
    """Create a signed JWT access token.

    Payload: {sub, role, iat, exp}
    Signed with HMAC-SHA256 using the configured JWT secret.
    """
    now = int(time.time())
    expire_minutes = cfg.jwt_expire_minutes
    payload = {
        "sub": username,
        "role": role,
        "iat": now,
        "exp": now + expire_minutes * 60,
    }

    header = {"alg": cfg.jwt_algorithm, "typ": "JWT"}
    header_b64 = _b64url_encode(_json.dumps(header).encode("utf-8"))
    payload_b64 = _b64url_encode(_json.dumps(payload).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}"

    signature = hmac.new(
        cfg.jwt_secret.encode("utf-8"),
        signing_input.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    signature_b64 = _b64url_encode(signature)

    return f"{signing_input}.{signature_b64}"


def decode_token(token: str) -> dict:
    """Decode and verify a JWT token. Returns the payload dict on success.

    Raises ValueError if token is invalid, expired, or signature doesn't match.
    """
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Invalid token format")

    header_b64, payload_b64, signature_b64 = parts
    signing_input = f"{header_b64}.{payload_b64}"

    # Verify signature
    expected_sig = hmac.new(
        cfg.jwt_secret.encode("utf-8"),
        signing_input.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    actual_sig = _b64url_decode(signature_b64)

    if not hmac.compare_digest(expected_sig, actual_sig):
        raise ValueError("Invalid token signature")

    # Decode payload
    payload_bytes = _b64url_decode(payload_b64)
    payload = _json.loads(payload_bytes)

    # Check expiration
    now = int(time.time())
    if payload.get("exp", 0) < now:
        raise ValueError("Token has expired")

    return payload


# ============ User Authentication ============


async def authenticate(username: str, password: str) -> dict | None:
    """Verify credentials and return user info dict, or None on failure."""
    from db import user_get

    user = await user_get(username)
    if user is None:
        return None
    if not verify_password(password, user["password_hash"]):
        return None
    return {
        "username": user["username"],
        "role": user["role"],
        "display_name": user["display_name"],
    }


async def seed_default_admin() -> None:
    """Create the default admin user if no users exist in the database.

    Credentials from config: default_admin_user / default_admin_password.
    """
    from db import user_list, user_upsert

    users = await user_list()
    if users:
        return  # Users already exist — don't overwrite

    username = cfg.default_admin_user
    password = cfg.default_admin_password
    pw_hash = hash_password(password)

    await user_upsert(
        username=username,
        password_hash=pw_hash,
        role="admin",
        display_name="管理员",
    )
    from logger import sys_logger

    sys_logger.info(f"[Auth] 已创建默认管理员: {username}")
