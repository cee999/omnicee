"""The one-line answer the engine gives for a symbol on every cycle.

"Silence is never an output" (AGENTS.md rule 4) already holds for the analysis
document. This turns it into something a person can read at a glance: which way
the market leans, how far that is from a trade, and what is in the way.

Nothing here is invented. Every figure comes from the analysis it summarises, and a
number that is not there is left out of the sentence, not filled in. A lean is the
agents' own direction, never a prediction, and a WAIT is never dressed up as a signal.
"""

from __future__ import annotations

from typing import Any

__all__ = ["build_verdict", "error_verdict", "no_data_verdict"]

_ACTIONABLE = {"LONG": "LONG", "BUY": "LONG", "SHORT": "SHORT", "SELL": "SHORT"}
MAX_MISSING = 5


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if value == value and abs(value) != float("inf") else None


def _strength(score: float | None, needed: float) -> str:
    if score is None or needed <= 0:
        return "unknown"
    ratio = score / needed
    return "strong" if ratio >= 1.0 else "moderate" if ratio >= 0.8 else "weak" if ratio >= 0.5 else "faint"


def build_verdict(doc: dict[str, Any], *, min_score: float, min_agreement: float = 0.55,
                  standing: bool = False) -> dict[str, Any]:
    """Summarise one analysis document.

    ``standing`` marks a signal that was announced earlier and is still live, so it
    reads as "still live" rather than as a second announcement.
    """
    symbol = str(doc.get("symbol") or "?")
    action = _ACTIONABLE.get(str(doc.get("action") or "").upper())
    consensus = doc.get("consensus") or {}
    lean = _ACTIONABLE.get(str(consensus.get("direction") or "").upper(), "NEUTRAL")
    score = _num((doc.get("score") or {}).get("final"))
    agreement = _num(consensus.get("agreement"))
    reasons = [str(r) for r in (doc.get("blockedReasons") or [])][:MAX_MISSING]
    regime = getattr(doc.get("regime"), "value", doc.get("regime"))

    verdict: dict[str, Any] = {
        "symbol": symbol,
        "status": "LIVE" if (action and standing) else "SIGNAL" if action else "WAIT",
        "lean": action or lean,
        "leanStrength": _strength(score, min_score) if (action or lean != "NEUTRAL") else "none",
        "score": score,
        "scoreNeeded": min_score,
        "scoreGap": None if score is None else round(max(0.0, min_score - score), 1),
        "agreement": agreement,
        "agreementNeeded": min_agreement,
        "regime": str(regime) if regime is not None else None,
        "missing": [] if action else reasons,
        "at": doc.get("timestamp"),
    }

    score_txt = "score unknown" if score is None else f"score {score:.0f} of {min_score:.0f} needed"
    if action and standing:
        verdict["headline"] = f"{action} on {symbol} is still live (announced earlier); {score_txt.replace(' of ', ', needs ')}."
    elif action:
        verdict["headline"] = f"{action} signal on {symbol}: {score_txt.replace(' of ', ', needs ')}."
    elif lean == "NEUTRAL":
        why = reasons[0] if reasons else "no direction cleared the checks"
        verdict["headline"] = f"No lean on {symbol}. Waiting: {why}."
    else:
        bits = [score_txt]
        if agreement is not None:
            bits.append(f"agents agree {agreement:.0%} ({min_agreement:.0%} needed)")
        tail = f" In the way: {reasons[0]}." if reasons else ""
        verdict["headline"] = f"Leaning {lean} on {symbol}, not a trade yet: {'; '.join(bits)}.{tail}"
    return verdict


def no_data_verdict(symbol: str, reason: str, at_ms: int | None = None) -> dict[str, Any]:
    """The answer when there is nothing to analyse: said plainly, not left blank."""
    return {"symbol": symbol, "status": "NO_DATA", "lean": "NEUTRAL", "leanStrength": "none",
            "score": None, "scoreNeeded": None, "scoreGap": None, "agreement": None,
            "agreementNeeded": None, "regime": None, "missing": [reason], "at": at_ms,
            "headline": f"No analysis for {symbol}: {reason}."}


def error_verdict(symbol: str, error: str, at_ms: int | None = None) -> dict[str, Any]:
    """The answer when analysis crashed: distinct from WAIT, so a fault never looks like calm."""
    return {"symbol": symbol, "status": "ERROR", "lean": "NEUTRAL", "leanStrength": "none",
            "score": None, "scoreNeeded": None, "scoreGap": None, "agreement": None,
            "agreementNeeded": None, "regime": None, "missing": [error[:200]], "at": at_ms,
            "headline": f"Analysis of {symbol} failed this cycle ({error[:80]}). This is a fault, not a WAIT."}
