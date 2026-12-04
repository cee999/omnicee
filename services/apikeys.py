"""API keys for institutional (machine) clients of ``/api/v1``.

Format: ``omk_<keyId 8 hex>_<secret 64 hex>``. The secret is 256 random bits,
so a plain SHA-256 is a sound at-rest hash (there is nothing to brute-force, so
a slow KDF would only add latency). The plaintext is shown once, at creation,
and never stored or logged; the lookup identifier is the public ``keyId``.

Verification results are cached briefly (CACHE_TTL_S) so a client polling every
second is not a Mongo read per request. That TTL is the worst-case delay before
a *revocation made on another instance* takes effect; revocation on this
instance evicts immediately.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

CACHE_TTL_S = 30.0
CACHE_MAX = 1000
KEY_RE = re.compile(r"^omk_([0-9a-f]{8})_([0-9a-f]{64})$")
NAME_MAX = 64


class Verdict(str, Enum):
    OK = "ok"
    INVALID = "invalid"          # malformed, unknown, wrong secret, or revoked
    UNAVAILABLE = "unavailable"  # key store unreachable: do NOT report as invalid


@dataclass(frozen=True, slots=True)
class VerifyResult:
    verdict: Verdict
    key_id: str | None = None


class KeyStore(Protocol):
    def insert_api_key(self, doc: dict) -> bool: ...
    def get_api_key(self, key_id: str) -> tuple[bool, dict | None]: ...
    def list_api_keys(self) -> list[dict] | None: ...
    def revoke_api_key(self, key_id: str, at_ms: int) -> bool: ...


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def clean_name(name: object) -> str | None:
    """A human label for the client: 1..64 printable characters, trimmed."""
    if not isinstance(name, str):
        return None
    n = name.strip()
    return n if 1 <= len(n) <= NAME_MAX and n.isprintable() else None


class ApiKeyService:
    def __init__(self, store: KeyStore) -> None:
        self._store = store
        self._cache: dict[str, tuple[float, str]] = {}  # sha256(raw key) -> (expires, keyId)

    def create(self, name: str, now_ms: int | None = None) -> dict | None:
        """Mint a key. Returns the public record plus the one-time plaintext, or
        None when the store could not persist it (then no key exists)."""
        label = clean_name(name)
        if label is None:
            raise ValueError("name must be 1-64 printable characters")
        key_id = secrets.token_hex(4)
        secret = secrets.token_hex(32)
        created = now_ms if now_ms is not None else int(time.time() * 1000)
        doc = {"keyId": key_id, "name": label, "hash": _hash(secret),
               "createdAt": created, "revokedAt": None}
        if not self._store.insert_api_key(doc):
            return None
        return {"keyId": key_id, "name": label, "createdAt": created,
                "apiKey": f"omk_{key_id}_{secret}"}

    def verify(self, raw: str | None) -> VerifyResult:
        """Check a presented key. May hit Mongo: call off the event loop."""
        m = KEY_RE.match(raw) if raw else None
        if raw is None or m is None:
            return VerifyResult(Verdict.INVALID)  # malformed: no DB lookup at all
        key_id, secret = m.groups()
        cache_key = _hash(raw)
        hit = self._cache.get(cache_key)
        if hit and hit[0] > time.monotonic():
            return VerifyResult(Verdict.OK, hit[1])
        reachable, rec = self._store.get_api_key(key_id)
        if not reachable:
            return VerifyResult(Verdict.UNAVAILABLE)
        # Always run the comparison, even for unknown keys, so timing does not
        # reveal which key ids exist.
        stored = str(rec.get("hash", "")) if rec else ""
        ok = hmac.compare_digest(_hash(secret).encode(), stored.encode())
        if not rec or not ok or rec.get("revokedAt") is not None:
            return VerifyResult(Verdict.INVALID)
        self._remember(cache_key, key_id)
        return VerifyResult(Verdict.OK, key_id)

    def revoke(self, key_id: str, now_ms: int | None = None) -> bool:
        done = self._store.revoke_api_key(
            key_id, now_ms if now_ms is not None else int(time.time() * 1000))
        self._cache = {k: v for k, v in self._cache.items() if v[1] != key_id}
        return done

    def list_keys(self) -> list[dict] | None:
        return self._store.list_api_keys()

    def _remember(self, cache_key: str, key_id: str) -> None:
        now = time.monotonic()
        if len(self._cache) >= CACHE_MAX:
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
            if len(self._cache) >= CACHE_MAX:
                self._cache.clear()
        self._cache[cache_key] = (now + CACHE_TTL_S, key_id)
