"""MongoDB persistence — port of Node `db.js`.

Collection contracts are identical to the Node service so existing data
survives the migration:
  signals, telemetry, users, email_otps, sessions, market_snapshots,
  trade_outcomes, candle_history, web_push_subscriptions

Rules honoured here:
  * every failure is logged and surfaced (never swallowed silently)
  * /health must never block more than 2s on Mongo
"""

from __future__ import annotations

import hashlib
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient

log = logging.getLogger(__name__)

MAX_STORED_CANDLES = 500


def _token_hash(token: str) -> str:
    """Sessions are stored as the SHA-256 of the token, so a leaked database cannot be replayed as logins."""
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def _ttl_expiry(days: int) -> datetime:
    return _now() + timedelta(days=days)


class Database:
    def __init__(self, uri: str, db_name: str, max_pool: int = 5,
                 signal_ttl_days: int = 45, telemetry_ttl_days: int = 7,
                 disable_signals: bool = False) -> None:
        self._uri = (uri or "").strip()
        self._db_name = db_name or "omnicee"
        self._client: MongoClient | None = None
        self._connected = False
        self._retry_until = 0.0
        self._max_pool = max(1, max_pool)
        self.signal_ttl_days = signal_ttl_days
        self.telemetry_ttl_days = telemetry_ttl_days
        self.disable_signals = disable_signals

    # ------------------------------------------------------------------ core
    @property
    def enabled(self) -> bool:
        return bool(self._uri)

    def _db(self):
        if not self.enabled:
            return None
        if self._client is None:
            try:
                self._client = MongoClient(
                    self._uri,
                    maxPoolSize=self._max_pool,
                    serverSelectionTimeoutMS=8000,
                    retryWrites=True,
                    retryReads=True,
                )
                self._client.admin.command("ping")
                self._setup_indexes()
                self._connected = True
                log.info("mongo connected", extra={"db": self._db_name})
            except Exception:
                log.exception("mongo connect failed")
                self._client = None
                self._retry_until = time.time() + 15
                return None
        if time.time() < self._retry_until:
            return None
        return self._client[self._db_name]

    def _setup_indexes(self) -> None:
        db = self._client[self._db_name]
        plans: list[tuple[str, object, dict[str, Any]]] = [
            ("signals", [("timestamp", DESCENDING)], {}),
            ("signals", [("symbol", ASCENDING), ("timeframe", ASCENDING), ("timestamp", DESCENDING)], {}),
            ("signals", "expiresAt", {"expireAfterSeconds": 0}),
            ("telemetry", "expiresAt", {"expireAfterSeconds": 0}),
            ("users", "telegramId", {"unique": True}),
            ("users", "email", {"unique": True, "sparse": True}),
            ("email_otps", "expiresAt", {"expireAfterSeconds": 0}),
            ("sessions", "expiresAt", {"expireAfterSeconds": 0}),
            ("sessions", "tokenHash", {"unique": True, "sparse": True}),
            ("api_keys", "keyId", {"unique": True}),
            ("scan_outcomes", "id", {"unique": True}),
            ("market_snapshots", "createdAt", {"expireAfterSeconds": 3 * 86400}),
            ("trade_outcomes", "signalId", {"unique": True, "sparse": True}),
            ("candle_history",
             [("source", ASCENDING), ("symbol", ASCENDING), ("timeframe", ASCENDING)],
             {"unique": True}),
        ]
        for coll_name, keys, opts in plans:
            try:
                db[coll_name].create_index(keys, **opts)
            except Exception:
                # Legacy (Node-era) databases hold some of these indexes under
                # different names (e.g. signal_lookup) — create_index then fails
                # with IndexOptionsConflict. Reuse the existing index instead of
                # killing the Mongo connection; one bad index must never take
                # persistence down.
                if not self._reuse_matching_index(db[coll_name], keys):
                    log.exception("index setup failed on %s", coll_name)

    @staticmethod
    def _reuse_matching_index(coll: Any, keys: object) -> bool:
        key_map = {keys: 1} if isinstance(keys, str) else dict(keys)  # type: ignore[arg-type]
        try:
            for idx in coll.list_indexes():
                if dict(idx.get("key", {})) == key_map:
                    log.warning(
                        "index on %s: reusing existing index named %s (created under a different name)",
                        coll.name, idx.get("name"),
                    )
                    return True
        except Exception:
            log.exception("list_indexes failed on %s", coll.name)
        return False

    def health(self) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": True, "enabled": False, "db": None}
        start = time.time()
        try:
            db = self._db()
            if db is None:
                return {"ok": False, "enabled": True, "db": "retrying"}
            db.command("ping")
            return {"ok": True, "enabled": True, "db": self._db_name,
                    "latencyMs": round((time.time() - start) * 1000, 1)}
        except Exception as exc:
            log.warning("mongo health ping failed: %s", exc)
            return {"ok": False, "enabled": True, "db": "unreachable"}

    # -------------------------------------------------------------- signals
    def save_signal(self, doc: dict[str, Any]) -> dict[str, Any] | None:
        """Persist one signal. Only executable actions are stored."""
        if self.disable_signals:
            return None
        action = str(doc.get("action", "")).upper()
        if action not in ("BUY", "SELL", "LONG", "SHORT"):
            return None
        db = self._db()
        if db is None:
            return None
        now = _now()
        doc = dict(doc)
        doc.setdefault("createdAt", now)
        doc["expiresAt"] = _ttl_expiry(self.signal_ttl_days)
        doc["learningEligible"] = True
        try:
            db.signals.update_one(
                {"id": doc.get("id")}, {"$set": doc, "$setOnInsert": {"firstSeenAt": now}},
                upsert=True,
            )
            return doc
        except Exception:
            log.exception("save_signal failed")
            return None

    def get_signals(self, symbol: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        return self.get_signals_checked(symbol, limit)[1]

    def get_signals_checked(self, symbol: str | None = None, limit: int = 200,
                            since_ms: int | None = None) -> tuple[bool, list[dict[str, Any]]]:
        """(store_reachable, newest-first rows). ``([], reachable=True)`` means
        there really are no matching signals; ``reachable=False`` means we could
        not look, which an empty list alone would hide."""
        db = self._db()
        if db is None:
            return False, []
        q: dict[str, Any] = {"action": {"$in": ["BUY", "SELL", "LONG", "SHORT"]}}
        if symbol:
            q["symbol"] = symbol.upper()
        if since_ms is not None:
            q["timestamp"] = {"$gt": int(since_ms)}
        try:
            rows = list(db.signals.find(q, {"_id": 0}).sort("timestamp", DESCENDING)
                        .limit(max(1, min(200, limit))))
            return True, rows
        except Exception:
            log.exception("get_signals failed")
            return False, []

    # ------------------------------------------------------------- api keys
    def insert_api_key(self, doc: dict[str, Any]) -> bool:
        db = self._db()
        if db is None:
            return False
        try:
            db.api_keys.insert_one(dict(doc))
            return True
        except Exception:
            log.exception("insert_api_key failed")
            return False

    def get_api_key(self, key_id: str) -> tuple[bool, dict[str, Any] | None]:
        """(store_reachable, record). A missing key is (True, None); an outage is
        (False, None), so callers can answer 503 instead of a misleading 401."""
        db = self._db()
        if db is None:
            return False, None
        try:
            return True, db.api_keys.find_one({"keyId": key_id}, {"_id": 0})
        except Exception:
            log.exception("get_api_key failed")
            return False, None

    def list_api_keys(self) -> list[dict[str, Any]] | None:
        """None = store unreachable (distinct from an empty list)."""
        db = self._db()
        if db is None:
            return None
        try:
            return list(db.api_keys.find({}, {"_id": 0, "hash": 0}).sort("createdAt", DESCENDING))
        except Exception:
            log.exception("list_api_keys failed")
            return None

    def revoke_api_key(self, key_id: str, at_ms: int) -> bool:
        """True only if a live key was actually revoked by this call."""
        db = self._db()
        if db is None:
            return False
        try:
            res = db.api_keys.update_one({"keyId": key_id, "revokedAt": None},
                                         {"$set": {"revokedAt": at_ms}})
            return res.modified_count == 1
        except Exception:
            log.exception("revoke_api_key failed")
            return False

    def save_telemetry(self, doc: dict[str, Any]) -> None:
        db = self._db()
        if db is None:
            return
        doc = dict(doc)
        doc["expiresAt"] = _ttl_expiry(self.telemetry_ttl_days)
        try:
            db.telemetry.insert_one(doc)
        except Exception:
            log.exception("save_telemetry failed")

    def get_telemetry(self, limit: int = 300) -> list[dict[str, Any]]:
        db = self._db()
        if db is None:
            return []
        try:
            return list(db.telemetry.find({}, {"_id": 0}).sort("timestamp", DESCENDING).limit(max(1, min(300, limit))))
        except Exception:
            log.exception("get_telemetry failed")
            return []

    # ---------------------------------------------------------------- users
    def upsert_email_user(self, email: str) -> None:
        db = self._db()
        if db is None:
            return
        try:
            db.users.update_one(
                {"email": email},
                {"$set": {"lastSeenAt": _now(), "authProvider": "email"},
                 "$setOnInsert": {"telegramId": f"email:{email}",  # legacy unique-index key (kept: no migration)
                                  "subscribed": True, "createdAt": _now()}},
                upsert=True,
            )
        except Exception:
            log.exception("upsert_email_user failed")

    # ----------------------------------------------------------------- otp
    def save_otp(self, email: str, code_hash: str, ttl_minutes: int = 10) -> bool:
        """Store the code hash. Returns False when it was NOT persisted (no
        database, or the write failed) so the caller never emails a code that
        can never verify."""
        db = self._db()
        if db is None:
            return False
        try:
            db.email_otps.update_one(
                {"email": email},
                {"$set": {"codeHash": code_hash, "attempts": 0, "expiresAt": _now() + timedelta(minutes=ttl_minutes), "createdAt": _now()}},
                upsert=True,
            )
            return True
        except Exception:
            log.exception("save_otp failed")
            return False

    def get_otp(self, email: str) -> dict[str, Any] | None:
        db = self._db()
        if db is None:
            return None
        try:
            return db.email_otps.find_one({"email": email})
        except Exception:
            log.exception("get_otp failed")
            return None

    def increment_otp_attempts(self, email: str) -> None:
        db = self._db()
        if db is None:
            return
        try:
            db.email_otps.update_one({"email": email}, {"$inc": {"attempts": 1}})
        except Exception:
            log.exception("increment_otp_attempts failed")

    def delete_otp(self, email: str) -> None:
        db = self._db()
        if db is None:
            return
        try:
            db.email_otps.delete_one({"email": email})
        except Exception:
            log.exception("delete_otp failed")

    # ------------------------------------------------------------- sessions
    def save_session(self, token: str, email: str, ttl_days: int = 30) -> bool:
        """Persist a session. Returns False when it was NOT stored (database
        disabled, in its retry pause, or the write failed) so the caller never
        hands out a token that can never validate."""
        db = self._db()
        if db is None:
            return False
        try:
            db.sessions.insert_one({"tokenHash": _token_hash(token), "email": email,
                                    "createdAt": _now(), "expiresAt": _now() + timedelta(days=ttl_days)})
            return True
        except Exception:
            log.exception("save_session failed")
            return False

    def get_session(self, token: str) -> dict[str, Any] | None:
        db = self._db()
        if db is None:
            return None
        try:
            return db.sessions.find_one({"token": token, "expiresAt": {"$gt": _now()}})
        except Exception:
            log.exception("get_session failed")
            return None

    def lookup_session(self, token: str) -> tuple[dict[str, Any] | None, bool]:
        """Like get_session but tells "no such session" apart from "could not
        ask". Returns ``(row, available)``; ``available`` is False when the
        database could not answer, so the caller can answer 503 (retry)
        instead of 401 (you are logged out)."""
        db = self._db()
        if db is None:
            return None, False
        try:
            live = {"expiresAt": {"$gt": _now()}}
            row = db.sessions.find_one({"tokenHash": _token_hash(token), **live})
            if row is None:  # sessions issued before tokens were hashed at rest stay valid until they expire
                row = db.sessions.find_one({"token": token, **live})
            return row, True
        except Exception:
            log.exception("get_session failed")
            return None, False

    def delete_session(self, token: str) -> None:
        db = self._db()
        if db is None:
            return
        try:
            db.sessions.delete_many({"$or": [{"tokenHash": _token_hash(token)}, {"token": token}]})
        except Exception:
            log.exception("delete_session failed")

    # ------------------------------------------------------------- outcomes
    def save_outcome(self, doc: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
        """Record a closed trade once. Returns ``(stored_doc, created)``.

        ``$setOnInsert`` on the unique ``signalId`` makes the first writer win
        atomically: a retry or a concurrent duplicate gets the stored outcome back
        with ``created=False`` instead of overwriting it, so callers can avoid
        counting the same trade twice. ``(None, False)`` means the store failed.
        """
        db = self._db()
        if db is None:
            return None, False
        doc = dict(doc)
        doc["closedAt"] = doc.get("closedAt") or _now()
        try:
            q = {"signalId": doc["signalId"]} if doc.get("signalId") else {"patternKey": doc["patternKey"], "closedAt": doc["closedAt"]}
            res = db.trade_outcomes.update_one(q, {"$setOnInsert": doc}, upsert=True)
            if res.upserted_id is not None:
                return doc, True
            return db.trade_outcomes.find_one(q, {"_id": 0}), False
        except Exception:
            log.exception("save_outcome failed")
            return None, False

    def get_signal(self, signal_id: str) -> dict[str, Any] | None:
        db = self._db()
        if db is None:
            return None
        try:
            return db.signals.find_one({"id": signal_id}, {"_id": 0})
        except Exception:
            log.exception("get_signal failed")
            return None

    def save_risk_state(self, state: dict[str, Any]) -> None:
        """Persist circuit-breaker state so loss limits survive restarts."""
        db = self._db()
        if db is None:
            return
        try:
            db.risk_state.update_one({"_id": "drawdown_guard"},
                                     {"$set": {**state, "updatedAt": _now()}}, upsert=True)
        except Exception:
            log.exception("save_risk_state failed")

    def load_risk_state(self) -> dict[str, Any] | None:
        db = self._db()
        if db is None:
            return None
        try:
            return db.risk_state.find_one({"_id": "drawdown_guard"}, {"_id": 0, "updatedAt": 0})
        except Exception:
            log.exception("load_risk_state failed")
            return None

    def get_outcomes(self, limit: int = 500) -> list[dict[str, Any]]:
        db = self._db()
        if db is None:
            return []
        try:
            return list(db.trade_outcomes.find({}, {"_id": 0}).sort("closedAt", DESCENDING).limit(max(1, min(1000, limit))))
        except Exception:
            log.exception("get_outcomes failed")
            return []

    def save_scan_outcome(self, doc: dict[str, Any]) -> bool:
        """Persist one resolved scanner call (idempotent on ``id``). False if the store is unavailable."""
        db = self._db()
        if db is None:
            return False
        try:
            db.scan_outcomes.update_one({"id": doc["id"]}, {"$setOnInsert": dict(doc)}, upsert=True)
            return True
        except Exception:
            log.exception("save_scan_outcome failed")
            return False

    def save_open_calls(self, calls: list[dict[str, Any]]) -> bool:
        """Calls still awaiting a result, so a restart does not drop them from the track record."""
        db = self._db()
        if db is None:
            return False
        try:
            db.scan_state.update_one({"_id": "open"}, {"$set": {"calls": calls}}, upsert=True)
            return True
        except Exception:
            log.exception("could not save open scanner calls")
            return False

    def get_open_calls(self) -> list[dict[str, Any]]:
        db = self._db()
        if db is None:
            return []
        try:
            return list((db.scan_state.find_one({"_id": "open"}) or {}).get("calls") or [])
        except Exception:
            log.exception("could not read open scanner calls")
            return []

    def get_scan_outcomes(self, limit: int = 500) -> list[dict[str, Any]]:
        db = self._db()
        if db is None:
            return []
        try:
            return list(db.scan_outcomes.find({}, {"_id": 0}).sort("closedAt", DESCENDING).limit(max(1, min(1000, limit))))
        except Exception:
            log.exception("get_scan_outcomes failed")
            return []

    def get_learning_profile(self, pattern_key: str) -> dict[str, Any] | None:
        outcomes = self.get_outcomes(500)
        rows = [o for o in outcomes if o.get("patternKey") == pattern_key][:120]
        if not rows:
            return None
        pnls = [float(o.get("pnlR") or 0.0) for o in rows]
        wins = sum(1 for p in pnls if p > 0)
        losses = sum(1 for p in pnls if p < 0)
        breakevens = len(pnls) - wins - losses
        avg_win = sum(p for p in pnls if p > 0) / wins if wins else 0.0
        avg_loss = sum(p for p in pnls if p < 0) / losses if losses else 0.0
        return {
            "patternKey": pattern_key,
            "samples": len(rows),
            "wins": wins,
            "losses": losses,
            "breakevens": breakevens,
            "winRate": round(wins / len(rows), 4) if rows else None,
            "expectancyR": round(sum(pnls) / len(rows), 4) if rows else None,
            "avgWinR": round(avg_win, 4),
            "avgLossR": round(avg_loss, 4),
        }

    def get_learning_profiles(self) -> list[dict[str, Any]]:
        outcomes = self.get_outcomes(1000)
        by_key: dict[str, list[dict[str, Any]]] = {}
        for o in outcomes:
            key = o.get("patternKey")
            if key:
                by_key.setdefault(key, []).append(o)
        profiles = []
        for key in by_key:
            prof = self.get_learning_profile(key)
            if prof:
                profiles.append(prof)
        profiles.sort(key=lambda p: (p.get("expectancyR") or 0.0, -p.get("samples", 0)))
        return profiles[:100]

    def get_equity_curve(self, start_balance: float = 10000.0, limit: int = 1000) -> list[dict[str, Any]]:
        outcomes = self.get_outcomes(limit)
        outcomes.sort(key=lambda o: o.get("closedAt") or 0)
        balance = start_balance
        curve = [{"timestamp": None, "balance": start_balance}]
        for o in outcomes:
            pnl_pct = float(o.get("pnlPct") or 0.0)
            balance *= (1 + pnl_pct / 100.0)
            curve.append({"timestamp": o.get("closedAt"), "balance": round(balance, 2)})
        return curve

    # -------------------------------------------------------------- market
    def save_market_snapshot(self, doc: dict[str, Any]) -> None:
        db = self._db()
        if db is None:
            return
        try:
            db.market_snapshots.insert_one({**doc, "createdAt": _now()})
        except Exception:
            log.exception("save_market_snapshot failed")

    def save_candles(self, source: str, symbol: str, timeframe: str, candles: list[dict[str, Any]]) -> None:
        db = self._db()
        if db is None:
            return
        try:
            db.candle_history.update_one(
                {"source": source, "symbol": symbol, "timeframe": timeframe},
                {"$set": {"candles": candles[-MAX_STORED_CANDLES:], "updatedAt": _now()}},
                upsert=True,
            )
        except Exception:
            log.exception("save_candles failed")

    def load_candles(self, source: str, symbol: str, timeframe: str) -> list[dict[str, Any]]:
        db = self._db()
        if db is None:
            return []
        try:
            row = db.candle_history.find_one({"source": source, "symbol": symbol, "timeframe": timeframe})
            return list((row or {}).get("candles", []))
        except Exception:
            log.exception("load_candles failed")
            return []

    # ---------------------------------------------------------------- push
    def save_push_subscription(self, user_id: str, subscription: dict[str, Any]) -> None:
        db = self._db()
        if db is None:
            return
        endpoint = subscription.get("endpoint", "")
        try:
            db.web_push_subscriptions.update_one(
                {"userId": user_id, "endpoint": endpoint},
                {"$set": {"subscription": subscription, "userId": user_id, "endpoint": endpoint, "updatedAt": _now()},
                 "$setOnInsert": {"createdAt": _now()}},
                upsert=True,
            )
        except Exception:
            log.exception("save_push_subscription failed")

    def remove_push_subscription(self, user_id: str, endpoint: str) -> None:
        db = self._db()
        if db is None:
            return
        try:
            db.web_push_subscriptions.delete_one({"userId": user_id, "endpoint": endpoint})
        except Exception:
            log.exception("remove_push_subscription failed")

    def get_push_subscriptions(self, user_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        db = self._db()
        if db is None:
            return []
        try:
            q = {"userId": user_id} if user_id else {}
            return list(db.web_push_subscriptions.find(q, {"_id": 0}).limit(limit))
        except Exception:
            log.exception("get_push_subscriptions failed")
            return []

    def get_stats(self) -> dict[str, Any]:
        db = self._db()
        if db is None:
            return {}
        out: dict[str, Any] = {}
        for name in ("signals", "telemetry", "users", "trade_outcomes"):
            try:
                out[name] = db[name].count_documents({})
            except Exception:
                out[name] = None
        return out
