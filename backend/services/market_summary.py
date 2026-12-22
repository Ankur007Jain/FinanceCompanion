from datetime import date

from sqlalchemy.orm import Session

from models import StockAnalysis


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return round(s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2, 2)


def build_market_summary(db: Session, summary_date: date | None = None) -> dict | None:
    """One day's market picture computed from the nightly analyses already stored. No AI, no cost."""
    if summary_date is None:
        latest = db.query(StockAnalysis.analysis_date).order_by(StockAnalysis.analysis_date.desc()).first()
        if not latest:
            return None
        summary_date = latest[0]

    rows = db.query(StockAnalysis).filter(StockAnalysis.analysis_date == summary_date).all()
    if not rows:
        return None

    verdicts: dict[str, int] = {}
    for a in rows:
        verdicts[a.verdict or "NONE"] = verdicts.get(a.verdict or "NONE", 0) + 1

    movers = sorted((a for a in rows if a.day_change_pct is not None), key=lambda a: a.day_change_pct)

    def _mover(a: StockAnalysis) -> dict:
        return {"ticker": a.ticker, "day_change_pct": round(a.day_change_pct, 2), "verdict": a.verdict}

    sectors: dict[str, list[float]] = {}
    for a in rows:
        if a.sector_etf and a.sector_day_chg is not None:
            sectors.setdefault(a.sector_etf, []).append(a.sector_day_chg)

    convictions = sorted(
        (a for a in rows if a.verdict in ("BUY", "SELL") and a.conviction_score is not None),
        key=lambda a: a.conviction_score,
        reverse=True,
    )

    return {
        "date": str(summary_date),
        "analyzed_count": len(rows),
        "sp500_day_chg": _median([a.sp500_day_chg for a in rows if a.sp500_day_chg is not None]),
        "verdict_counts": verdicts,
        "top_gainers": [_mover(a) for a in reversed(movers[-3:]) if a.day_change_pct > 0],
        "top_losers": [_mover(a) for a in movers[:3] if a.day_change_pct < 0],
        "sector_moves": sorted(
            ({"sector_etf": etf, "day_chg": _median(v)} for etf, v in sectors.items()),
            key=lambda s: s["day_chg"] or 0,
            reverse=True,
        ),
        "important_days": [
            {"ticker": a.ticker, "verdict": a.verdict, "reason": a.importance_reason}
            for a in rows
            if a.is_important_day
        ],
        "strongest_convictions": [
            {"ticker": a.ticker, "verdict": a.verdict, "conviction_score": a.conviction_score}
            for a in convictions[:5]
        ],
    }
