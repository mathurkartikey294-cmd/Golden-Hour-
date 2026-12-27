"""Role-based auth, signed bearer tokens, and sliding-window rate limiter (T18 — Phase 2).

Owner: Pushpit.
Hard rules:
- Pure Python stdlib crypto (`hmac`, `hashlib.scrypt`, `secrets`) — no extra deps.
- Never hardcode production passwords or secret keys.
- When `AUTH_ENABLED=true`, `AUTH_SECRET_KEY` MUST be set in env.
- When `AUTH_ENABLED=false` (default for Phase 1 `T13` demo compatibility), role guards
  pass through while the public intake rate limiter remains configurable.
- Never trust client-supplied `actor_id` in the audit log when auth is enabled.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from enum import Enum
from typing import Any

from fastapi import HTTPException, Request, status


class Role(str, Enum):
    DISPATCHER = "DISPATCHER"
    CREW = "CREW"
    HOSPITAL = "HOSPITAL"


@dataclass(frozen=True)
class AuthUser:
    username: str
    role: Role
    password_hash: str  # format: scrypt$<hex_salt>$<hex_digest>
    hospital_id: str | None = None
    ambulance_id: str | None = None


@dataclass(frozen=True)
class AuthPrincipal:
    actor_id: str
    role: Role
    hospital_id: str | None = None
    ambulance_id: str | None = None
    authenticated: bool = True


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


def hash_password(password: str, *, salt_hex: str | None = None) -> str:
    """Hash a password with scrypt (`scrypt$<salt_hex>$<digest_hex>`)."""
    if not password:
        raise ValueError("Password must be non-empty.")
    salt = bytes.fromhex(salt_hex) if salt_hex else os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification against a `scrypt$` hash."""
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    _, salt_hex, expected_hex = parts
    candidate = hash_password(password, salt_hex=salt_hex)
    return hmac.compare_digest(candidate, stored_hash)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def load_users_from_env(raw_json: str | None = None) -> dict[str, AuthUser]:
    """Load users from `AUTH_USERS_JSON` env var.

    Each entry maps `username -> {password_hash, role, hospital_id?, ambulance_id?}`.
    """
    raw = raw_json if raw_json is not None else os.getenv("AUTH_USERS_JSON", "{}")
    if not raw.strip():
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("AUTH_USERS_JSON must be a JSON object.")

    users: dict[str, AuthUser] = {}
    for username, meta in parsed.items():
        if not isinstance(meta, dict):
            raise ValueError(f"User entry for '{username}' must be an object.")
        if "password_hash" not in meta or not str(meta["password_hash"]).startswith("scrypt$"):
            raise ValueError(
                f"User '{username}' must define a 'password_hash' starting with 'scrypt$'."
            )
        role = Role(str(meta["role"]).upper())
        users[str(username)] = AuthUser(
            username=str(username),
            role=role,
            password_hash=str(meta["password_hash"]),
            hospital_id=str(meta["hospital_id"]) if meta.get("hospital_id") else None,
            ambulance_id=str(meta["ambulance_id"]) if meta.get("ambulance_id") else None,
        )
    return users


class AuthManager:
    """Issues and verifies HMAC-SHA256 expiring bearer tokens."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        secret_key: str | None = None,
        users: dict[str, AuthUser] | None = None,
        token_ttl_sec: int = 3600,
    ) -> None:
        self.enabled = enabled
        self.token_ttl_sec = token_ttl_sec
        self.users = users if users is not None else {}
        if self.enabled:
            if not secret_key or len(secret_key.strip()) < 16:
                raise ValueError(
                    "AUTH_SECRET_KEY (>=16 chars) is required when AUTH_ENABLED=true."
                )
            self._secret = secret_key.strip().encode("utf-8")
        else:
            self._secret = (secret_key or "").encode("utf-8")

    @classmethod
    def from_env(cls, *, enabled_override: bool | None = None) -> AuthManager:
        enabled = enabled_override if enabled_override is not None else _env_bool("AUTH_ENABLED", False)
        return cls(
            enabled=enabled,
            secret_key=os.getenv("AUTH_SECRET_KEY"),
            users=load_users_from_env() if enabled else {},
            token_ttl_sec=_env_int("AUTH_TOKEN_TTL_SEC", 3600),
        )

    def authenticate(self, username: str, password: str) -> AuthPrincipal | None:
        user = self.users.get(username)
        if user is None or not verify_password(password, user.password_hash):
            return None
        return AuthPrincipal(
            actor_id=user.username,
            role=user.role,
            hospital_id=user.hospital_id,
            ambulance_id=user.ambulance_id,
            authenticated=True,
        )

    def issue_token(self, principal: AuthPrincipal, *, now_sec: float | None = None) -> str:
        if not self._secret:
            raise ValueError("Cannot issue token without AUTH_SECRET_KEY.")
        issued_at = int(time.time() if now_sec is None else now_sec)
        header = {"alg": "HS256", "typ": "JWT"}
        payload: dict[str, Any] = {
            "sub": principal.actor_id,
            "role": principal.role.value,
            "iat": issued_at,
            "exp": issued_at + self.token_ttl_sec,
        }
        if principal.hospital_id:
            payload["hospital_id"] = principal.hospital_id
        if principal.ambulance_id:
            payload["ambulance_id"] = principal.ambulance_id

        encoded_header = _b64u_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        encoded_payload = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{encoded_header}.{encoded_payload}".encode("ascii")
        sig = hmac.new(self._secret, signing_input, hashlib.sha256).digest()
        return f"{encoded_header}.{encoded_payload}.{_b64u_encode(sig)}"

    def verify_token(self, token: str, *, now_sec: float | None = None) -> AuthPrincipal:
        if not self._secret:
            raise ValueError("AUTH_SECRET_KEY not configured.")
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("Malformed bearer token.")
        encoded_header, encoded_payload, encoded_sig = parts
        signing_input = f"{encoded_header}.{encoded_payload}".encode("ascii")
        expected_sig = _b64u_encode(
            hmac.new(self._secret, signing_input, hashlib.sha256).digest()
        )
        if not hmac.compare_digest(encoded_sig, expected_sig):
            raise ValueError("Invalid bearer token signature.")

        hdr = json.loads(_b64u_decode(encoded_header).decode("utf-8"))
        if not isinstance(hdr, dict) or hdr.get("alg") != "HS256":
            raise ValueError("Unsupported bearer token algorithm.")
        payload = json.loads(_b64u_decode(encoded_payload).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Malformed bearer token payload.")
        exp_raw = payload.get("exp", 0)
        if isinstance(exp_raw, bool) or not isinstance(exp_raw, (int, float)):
            raise ValueError("Malformed bearer token expiry.")
        now = int(time.time() if now_sec is None else now_sec)
        if int(exp_raw) <= now:
            raise ValueError("Bearer token expired.")

        return AuthPrincipal(
            actor_id=str(payload["sub"]),
            role=Role(str(payload["role"])),
            hospital_id=str(payload["hospital_id"]) if payload.get("hospital_id") else None,
            ambulance_id=str(payload["ambulance_id"]) if payload.get("ambulance_id") else None,
            authenticated=True,
        )


def extract_principal_from_request(auth: AuthManager, request: Request) -> AuthPrincipal:
    """Authenticate request when `auth.enabled` is True; return dev principal when disabled."""
    if not auth.enabled:
        return AuthPrincipal(actor_id="dev_mode", role=Role.DISPATCHER, authenticated=False)

    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization Bearer header.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = header[len("Bearer ") :].strip()
    try:
        return auth.verify_token(token)
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


class SlidingWindowRateLimiter:
    """Thread-safe per-key sliding-window rate limiter with bounded memory eviction."""

    def __init__(
        self,
        *,
        max_requests: int = 30,
        window_sec: float = 60.0,
        max_keys: int = 10_000,
    ) -> None:
        if max_requests <= 0 or window_sec <= 0:
            raise ValueError("max_requests and window_sec must be positive.")
        self.max_requests = max_requests
        self.window_sec = window_sec
        self.max_keys = max_keys
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._ops = 0

    @classmethod
    def from_env(cls) -> SlidingWindowRateLimiter:
        return cls(
            max_requests=_env_int("RATE_LIMIT_INTAKE_PER_MIN", 30),
            window_sec=60.0,
        )

    def _evict_expired(self, cutoff: float) -> None:
        stale = [k for k, q in self._hits.items() if not q or q[-1] <= cutoff]
        for k in stale:
            self._hits.pop(k, None)

    def check(self, key: str, *, now: float | None = None) -> tuple[bool, int]:
        """Return `(allowed, retry_after_sec)` for the given client key."""
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_sec
        with self._lock:
            self._ops += 1
            if self._ops % 128 == 0 or len(self._hits) >= self.max_keys:
                self._evict_expired(cutoff)
            if key not in self._hits and len(self._hits) >= self.max_keys:
                # Reject new churned keys conservatively instead of allowing unbounded RAM growth.
                return False, max(1, int(self.window_sec))
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(1, int(self.window_sec - (ts - bucket[0])) + 1)
                return False, retry_after
            bucket.append(ts)
            return True, 0
