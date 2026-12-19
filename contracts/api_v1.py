"""Public, versioned API contract (``/api/v1``).

This is what an integrating institution codes against, so it is deliberately
strict and boring:

* camelCase on the wire, snake_case in Python.
* Unknown is ``null``. Nothing is ever defaulted to zero or to a plausible
  value (AGENTS.md rule 1).
* Every quote says how old it is and whether it is live, stale or absent.
* Every signal says whether its confidence is calibrated, and lists any
  data-quality problem found in it rather than hiding the signal or "fixing" it.
* Additive changes only within ``v1``: new optional fields are fine, renaming,
  removing or re-typing a field means ``/api/v2``.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

API_VERSION: Literal["v1"] = "v1"


class _Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True)


class Side(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"


class QuoteStatus(str, Enum):
    LIVE = "live"        # received within the freshness window
    STALE = "stale"      # a price exists but is older than the window
    NO_DATA = "no_data"  # nothing received yet for this symbol


class AgentVoteV1(_Model):
    agent: str
    direction: Literal["LONG", "SHORT", "FLAT"] | None = None
    score: float | None = Field(default=None, description="Signed conviction, -1..+1")
    weight: float | None = None
    ok: bool | None = Field(default=None, description="False when the agent failed")


class ConsensusV1(_Model):
    direction: Literal["LONG", "SHORT", "FLAT"] | None = None
    raw_score: float | None = None
    agreement: float | None = Field(default=None, description="Share of weight that agreed, 0..1")
    participating: int | None = None
    failed: int | None = Field(default=None, description="Agents excluded because they errored")


class TargetV1(_Model):
    price: float
    rr: float | None = Field(default=None, description="Reward:risk at this target")
    close_pct: float | None = Field(default=None, description="Share of position to close here")


class SignalV1(_Model):
    id: str
    symbol: str
    timeframe: str | None = None
    side: Side
    state: str | None = Field(
        default=None, description="candidate | validated | approved | executed | ... (lowercase)")
    grade: Literal["A", "B", "C", "D"] | None = None
    score: float | None = Field(default=None, description="Engine score 0..100, NOT a probability")
    confidence: float | None = Field(
        default=None, ge=0.0, le=1.0,
        description="Calibrated win probability. null until enough closed outcomes exist.")
    confidence_basis: Literal["calibrated", "uncalibrated"]
    regime: str | None = None
    entry: float | None = None
    stop_loss: float | None = None
    targets: list[TargetV1] = Field(default_factory=list)
    risk_reward: float | None = Field(
        default=None, description="Reward:risk to the first target, derived from entry/stop/target")
    consensus: ConsensusV1 | None = None
    votes: list[AgentVoteV1] = Field(default_factory=list)
    rationale: list[str] = Field(default_factory=list)
    created_at: int = Field(description="Unix ms when the signal was generated")
    age_ms: int = Field(ge=0, description="Server-computed age at response time")
    data_quality: list[str] = Field(
        default_factory=list,
        description="Problems found in the stored signal. Empty means none detected.")


class SignalsResponse(_Model):
    api_version: Literal["v1"] = API_VERSION
    generated_at: int
    data_available: bool = Field(
        description="False when the signal store is unreachable: an empty list is then "
                    "NOT evidence that no signals exist.")
    count: int
    signals: list[SignalV1]


class QuoteV1(_Model):
    symbol: str
    status: QuoteStatus
    price: float | None = None
    bid: float | None = None
    ask: float | None = None
    source: str | None = None
    received_at: int | None = Field(default=None, description="Unix ms the tick reached this server")
    age_ms: int | None = Field(default=None, description="Server-computed age at response time")
    market_open: bool | None = Field(
        default=None,
        description="Weekly-calendar state of the instrument's market (null = instrument not "
                    "recognised). Holidays and the daily maintenance break are not modelled.")
    closure_explains_age: bool = Field(
        default=False,
        description="True only when the quote is not live AND the market is closed AND the last "
                    "tick arrived up to the closure. False for a quote that went quiet while "
                    "the market was open, which is a feed problem.")


class MarketResponse(_Model):
    api_version: Literal["v1"] = API_VERSION
    generated_at: int
    max_age_ms: int = Field(description="A quote older than this is reported as stale")
    live_count: int
    stale_count: int
    no_data_count: int
    quotes: list[QuoteV1]


class StatusResponse(_Model):
    api_version: Literal["v1"] = API_VERSION
    generated_at: int
    engine_running: bool | None = None
    signal_store_available: bool | None = None
    symbols_total: int
    symbols_live: int
    symbols_stale_unexplained: int = Field(
        default=0,
        description="Symbols that are not live and are NOT explained by a market closure. "
                    "Alert on this, not on symbolsLive, which dips every weekend.")
    max_price_age_ms: int


class SymbolVerdict(_Model):
    """The engine's latest one-line answer for a symbol. Always present for every
    configured symbol: ``NO_DATA`` and ``ERROR`` are answers, not omissions."""

    symbol: str
    status: Literal["SIGNAL", "LIVE", "WAIT", "NO_DATA", "ERROR"]
    lean: Literal["LONG", "SHORT", "NEUTRAL"]
    lean_strength: str = Field(description="strong / moderate / weak / faint / none / unknown, "
                                           "relative to the score needed. A lean is not a prediction.")
    score: float | None = None
    score_needed: float | None = None
    score_gap: float | None = None
    agreement: float | None = None
    agreement_needed: float | None = None
    regime: str | None = None
    missing: list[str] = Field(default_factory=list,
                               description="What is in the way of a trade, as the engine states it.")
    headline: str
    at: int | None = Field(default=None, description="When the analysis was made, unix ms.")
    age_ms: int | None = Field(default=None, description="How old the answer is now. Judge freshness by this.")


class VerdictsResponse(_Model):
    api_version: Literal["v1"] = API_VERSION
    generated_at: int
    engine_running: bool | None = None
    count: int
    verdicts: list[SymbolVerdict]


class ApiKeyCreated(_Model):
    key_id: str
    name: str
    api_key: str = Field(description="Shown ONCE. Only a hash is stored.")
    created_at: int


class ApiKeyInfo(_Model):
    key_id: str
    name: str
    created_at: int
    revoked_at: int | None = None


class ApiKeyList(_Model):
    keys: list[ApiKeyInfo]


__all__ = [
    "API_VERSION",
    "AgentVoteV1",
    "ApiKeyCreated",
    "ApiKeyInfo",
    "ApiKeyList",
    "ConsensusV1",
    "MarketResponse",
    "QuoteStatus",
    "QuoteV1",
    "Side",
    "SignalV1",
    "SignalsResponse",
    "StatusResponse",
    "TargetV1",
]
