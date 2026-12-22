"""Central configuration.

Every setting the Python service uses is declared here and validated once at
boot. Nothing anywhere else in the package reads os.environ directly.

Design rules:
  * No silent defaults for anything that affects money. Risk limits must be
    explicit or the service refuses to start in production.
  * Env names are shared with the Node service where the meaning is identical,
    so a single Render env group configures both.
  * Validation failure is fatal at boot, never a surprise at 3am mid-signal.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import ClassVar, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Env = Literal["development", "test", "staging", "production"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )

    # ---- runtime -------------------------------------------------------
    NODE_ENV: Env = "development"
    PORT: int = 8000
    LOG_LEVEL: Literal["debug", "info", "warn", "error"] = "info"
    SERVICE_NAME: str = "omnicee-brain"

    # ---- auth ----------------------------------------------------------
    # Browser/API surface.
    APP_ACCESS_TOKEN: str = ""
    EA_SECRET: str = ""
    TRADINGVIEW_WEBHOOK_SECRET: str = ""
    # Institutional default: nothing is readable without a login. Opt in to
    # public read-only dashboards explicitly.
    PUBLIC_DASHBOARD_READ: bool = False
    EMAIL_AUTH_REQUIRED: bool = True
    CORS_ORIGIN: str = ""
    # ---- rate limiting (requests per minute; see services/ratelimit.py) ----
    # One open dashboard tab polls ~105 req/min, so READ must leave headroom for
    # several tabs per user. WRITE/AUTH are the abuse-sensitive tiers and stay low.
    RATE_LIMIT_ENABLED: bool = True  # emergency kill switch only
    RATE_LIMIT_READ_PER_MIN: int = Field(default=600, ge=1)
    RATE_LIMIT_WRITE_PER_MIN: int = Field(default=60, ge=1)
    RATE_LIMIT_AUTH_PER_MIN: int = Field(default=10, ge=1)
    # Pre-auth flood guard per IP, so unauthenticated floods cannot reach the
    # session lookup (Mongo). Above READ so one NAT'd office is not starved.
    RATE_LIMIT_IP_PER_MIN: int = Field(default=1800, ge=1)
    EA_RATE_LIMIT_PER_MIN: int = Field(default=300, ge=1)
    # Per API key on /api/v1 (applied after the key is verified).
    RATE_LIMIT_CLIENT_PER_MIN: int = Field(default=300, ge=1)
    # Reverse proxies in front of this service that append to X-Forwarded-For.
    # 0 = trust no header (use the socket peer). Wrong values only change which
    # address is bucketed; they never open a spoofing hole (see client_ip).
    TRUSTED_PROXY_HOPS: int = Field(default=1, ge=0, le=5)

    # ---- email OTP ------------------------------------------------------
    OTP_PEPPER: str = "omnicee-local-dev-otp"
    BREVO_API_KEY: str = ""
    EMAIL_FROM: str = "OMNICEE <noreply@omnicee.app>"
    ALLOW_DEV_OTP: bool = False
    # Who may sign in. Empty = anyone with a working email (the default). Set either to restrict access.
    ALLOWED_EMAILS: str = ""
    ALLOWED_EMAIL_DOMAINS: str = ""

    # ---- alerts (web push) ----------------------------------------------
    WEB_PUSH_SUBJECT: str = ""
    WEB_PUSH_PUBLIC_KEY: str = ""
    WEB_PUSH_PRIVATE_KEY: str = ""

    # ---- persistence ----------------------------------------------------
    MONGODB_URI: str = ""
    MONGODB_DB: str = "omnicee"
    MONGODB_MAX_POOL: int = 5
    MONGODB_SIGNAL_TTL_DAYS: int = Field(default=45, ge=1)
    MONGODB_TELEMETRY_TTL_DAYS: int = Field(default=7, ge=1)
    DISABLE_MONGO_SIGNALS: bool = False
    CANDLE_PERSIST_INTERVAL_MS: int = Field(default=15_000, ge=1_000)

    # ---- market universe ------------------------------------------------
    SYMBOLS: str = "BTCUSDT,ETHUSDT,XAUUSD,USOIL,UUP,EURUSD,GBPUSD,USDJPY"
    TIMEFRAMES: str = "M15,H1,H4,D1"

    # ---- engine loop -----------------------------------------------------
    DISABLE_ENGINE: bool = False
    MIN_SIGNAL_SCORE: float = Field(default=75.0, ge=0.0, le=100.0)
    GOLD_MIN_SCORE: float = Field(default=52.0, ge=0.0, le=100.0)
    ANALYSIS_INTERVAL_MS: int = Field(default=45_000, ge=1_000)
    # Backstop for the signal lifecycle: a signal normally ends when price reaches its
    # stop or target; if neither happens this long after emission it stops suppressing
    # repeats of the same setup.
    SIGNAL_MAX_ACTIVE_HOURS: float = Field(default=24.0, gt=0.0, le=168.0)
    # A symbol on a 3-loss streak is blocked only while those losses are this recent (hours);
    # a blocked symbol records no new outcomes, so an unbounded streak would never end.
    SYMBOL_LOSS_COOLDOWN_HOURS: float = Field(default=24.0, gt=0.0, le=168.0)
    # Exposure across live signals (a live signal is an open position as far as OMNICEE
    # knows: it has not reached its stop/target and no outcome has been recorded).
    MAX_OPEN_SIGNALS: int = Field(default=5, ge=1, le=50)
    MAX_CORRELATED_SIGNALS: int = Field(default=2, ge=1, le=10)
    ADAPTIVE_THROTTLE: bool = True
    SIGNAL_SOFT_GATES: bool = True
    REQUIRE_KILLZONE: bool = False
    DXY_SYMBOL: str = "UUP"
    EQUITY_INDEX_SYMBOL: str = "SPY"
    BOOT_GRACE_MS: int = Field(default=60_000, ge=0)
    BROKER_PRICE_HOLD_MS: int = Field(default=15_000, ge=0)

    # ---- validation engines ----------------------------------------------
    BAYES_PRIOR: float = Field(default=0.50, ge=0.0, le=1.0)
    BAYES_MIN_POSTERIOR: float = Field(default=0.52, ge=0.0, le=1.0)
    MC_SIMULATIONS: int = Field(default=5000, ge=100)
    MC_MIN_WIN_PROB: float = Field(default=0.55, ge=0.0, le=1.0)
    MC_MIN_EXPECTED_R: float = Field(default=0.3, ge=0.0)
    STAT_MIN_TESTS: int = Field(default=5, ge=1)
    STAT_SIGNIFICANCE: float = Field(default=0.05, gt=0.0, lt=1.0)
    WF_MIN_SAMPLES: int = Field(default=20, ge=5)
    WF_MIN_WFE: float = Field(default=0.35, ge=0.0)
    ENSEMBLE_MIN_SCORE: float = Field(default=60.0, ge=0.0, le=100.0)
    LEARNING_MIN_SAMPLES: int = Field(default=6, ge=1)
    LEARNING_WARN_WIN_RATE: float = Field(default=0.42, ge=0.0, le=1.0)
    LEARNING_BLOCK_WIN_RATE: float = Field(default=0.28, ge=0.0, le=1.0)

    # ---- feed keys -------------------------------------------------------
    FINNHUB_API_KEY: str = ""
    FMP_API_KEY: str = ""
    ALPHA_VANTAGE_API_KEY: str = ""
    TWELVE_DATA_API_KEY: str = ""
    TIINGO_API_KEY: str = ""
    EODHD_API_TOKEN: str = ""
    STOCKDATA_API_TOKEN: str = ""
    ALETHEIA_API_KEY: str = ""
    FRED_API_KEY: str = ""
    PARSE_API_KEY: str = ""
    DERIV_APP_ID: str = "1089"
    MYFXBOOK_EMAIL: str = ""
    MYFXBOOK_PASSWORD: str = ""
    DISABLE_DERIV: bool = False
    DISABLE_EXCHANGERATE: bool = False
    DISABLE_TREASURY: bool = False
    DISABLE_YAHOO_QUOTES: bool = False
    DISABLE_TRADINGVIEW: bool = False
    DISABLE_KRAKEN: bool = False
    DISABLE_HISTORY: bool = False
    DISABLE_SCANNER: bool = False
    DISABLE_NEWSDESK: bool = False
    NEWS_EXTRA_FEEDS: str = ""   # comma-separated extra RSS/Atom URLs
    SCANNER_INTERVAL_S: float = Field(default=8.0, ge=2.0)
    DISABLE_TWELVE_DATA: bool = False
    DISABLE_STOCKDATA: bool = False
    # Requests/day each keyed provider may use; the pollers space themselves to fit.
    TWELVE_DATA_DAILY_BUDGET: int = Field(default=700, ge=1)
    STOCKDATA_DAILY_BUDGET: int = Field(default=90, ge=1)
    DISABLE_BIQUOTE: bool = False
    DISABLE_FRANKFURTER: bool = False

    # ---- analysis tuning -------------------------------------------------
    MIN_BARS_FOR_ANALYSIS: int = Field(default=120, ge=30)
    ANALYSIS_TIMEOUT_MS: int = Field(default=4000, ge=250)
    AGENT_TIMEOUT_MS: int = Field(default=1500, ge=100)

    # ---- ensemble --------------------------------------------------------
    ENSEMBLE_MIN_CONFIDENCE: float = Field(default=0.62, ge=0.0, le=1.0)
    ENSEMBLE_MIN_AGENTS: int = Field(default=3, ge=1)
    CALIBRATION_MIN_SAMPLES: int = Field(default=80, ge=20)

    # ---- risk ------------------------------------------------------------
    ACCOUNT_BALANCE: float = Field(default=0.0, ge=0.0)
    RISK_PCT_PER_TRADE: float = Field(default=0.5, gt=0.0, le=5.0)
    MAX_DAILY_LOSS_PCT: float = Field(default=3.0, gt=0.0, le=100.0)
    MAX_DRAWDOWN_PCT: float = Field(default=10.0, gt=0.0, le=100.0)
    MAX_CONSEC_LOSS: int = Field(default=4, ge=1)
    MAX_TRADES_PER_DAY: int = Field(default=8, ge=1)
    KELLY_FRACTION_CAP: float = Field(default=0.25, gt=0.0, le=1.0)

    # ---- staleness -------------------------------------------------------
    # A price older than this is not a price. Never analyse on stale data.
    MAX_PRICE_AGE_MS: int = Field(default=90_000, ge=1_000)

    @field_validator("SYMBOLS", "TIMEFRAMES")
    @classmethod
    def _non_empty_csv(cls, v: str) -> str:
        cleaned = ",".join(p.strip().upper() for p in v.split(",") if p.strip())
        if not cleaned:
            raise ValueError("must contain at least one entry")
        return cleaned

    # Fields expressed on a 0.0-1.0 scale. The retired Node service carried
    # some of these on a 0-100 scale, and stale env groups (Render) may still
    # hold e.g. ENSEMBLE_MIN_CONFIDENCE=60. Normalise >1 down by /100 instead
    # of refusing to boot.
    _ZERO_ONE_SCALE: ClassVar[tuple[str, ...]] = (
        "BAYES_PRIOR",
        "BAYES_MIN_POSTERIOR",
        "MC_MIN_WIN_PROB",
        "ENSEMBLE_MIN_CONFIDENCE",
        "LEARNING_WARN_WIN_RATE",
        "LEARNING_BLOCK_WIN_RATE",
        "KELLY_FRACTION_CAP",
    )

    @field_validator(*_ZERO_ONE_SCALE, mode="before")
    @classmethod
    def _normalize_legacy_percent(cls, v: object) -> object:
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return v / 100.0 if v > 1.0 else v
        if isinstance(v, str):
            try:
                f = float(v.strip())
            except ValueError:
                return v  # let pydantic raise a proper type error
            return f / 100.0 if f > 1.0 else v
        return v

    @model_validator(mode="before")
    @classmethod
    def _trim_all_strings(cls, data: object) -> object:
        # Pasted env values routinely carry trailing whitespace/newlines
        # (Render's env-var UI is especially prone to this). This exact
        # class of bug has already broken Mongo, the app token, and now
        # Brevo email delivery — each time because one specific field was
        # hand-added to a trim list. Trim every string field once, here,
        # instead of trusting that list to stay complete.
        if isinstance(data, dict):
            return {k: (v.strip() if isinstance(v, str) else v) for k, v in data.items()}
        return data

    @model_validator(mode="after")
    def _production_requirements(self) -> Settings:
        if self.NODE_ENV == "production":
            missing = [
                name
                for name in ("EA_SECRET", "MONGODB_URI")
                if not getattr(self, name)
            ]
            if missing:
                raise ValueError(
                    "production requires these env vars to be set: "
                    + ", ".join(missing)
                )
            if self.EMAIL_AUTH_REQUIRED and self.OTP_PEPPER == "omnicee-local-dev-otp":
                raise ValueError(
                    "production requires OTP_PEPPER to be set to a private random value "
                    "(the built-in default is public in the repo)"
                )
        return self

    # ---- derived ---------------------------------------------------------
    def email_allowed(self, email: str) -> bool:
        """True when sign-in is open, or the address / its domain is on the allow-list."""
        emails = {e.strip().lower() for e in self.ALLOWED_EMAILS.split(",") if e.strip()}
        domains = {d.strip().lower().lstrip("@") for d in self.ALLOWED_EMAIL_DOMAINS.split(",") if d.strip()}
        if not emails and not domains:
            return True
        addr = (email or "").strip().lower()
        return addr in emails or addr.rpartition("@")[2] in domains

    @property
    def symbols(self) -> list[str]:
        return self.SYMBOLS.split(",")

    @property
    def timeframes(self) -> list[str]:
        return self.TIMEFRAMES.split(",")

    @property
    def is_production(self) -> bool:
        return self.NODE_ENV == "production"

    @property
    def mongo_enabled(self) -> bool:
        return bool(self.MONGODB_URI)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached singleton. Call this, never construct Settings() directly."""
    return Settings()


def reset_settings_cache() -> None:
    """Test helper: drop the cache so env changes take effect."""
    get_settings.cache_clear()


__all__ = ["Env", "Settings", "get_settings", "os", "reset_settings_cache"]
