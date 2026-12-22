"""Read-only data for the thinkalong podcast app. One secret key, GET only, market-wide analysis."""
import hmac
import os
import re
import time
from collections import deque
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db
from models import StockAnalysis, StockMemory
from routers.analysis import _fetch_horizons, _with_horizon
from schemas import StockAnalysisOut
from services.ask_once import ask_once
from services.market_summary import build_market_summary

_MIN_KEY_LENGTH = 32
_MAX_PER_MINUTE = 120
_ASK_PER_MINUTE = 20
_recent: deque[float] = deque()
_recent_asks: deque[float] = deque()
_TICKER_RE = re.compile(r"^[A-Z0-9.\-^=]{1,12}$")


def require_thinkalong_key(authorization: str = Header(default="")) -> None:
    expected = os.getenv("THINKALONG_API_KEY", "")
    if len(expected) < _MIN_KEY_LENGTH:
        raise HTTPException(status_code=503, detail="Thinkalong access is not configured.")
    token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
    if not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid key.")
    now = time.monotonic()
    while _recent and now - _recent[0] > 60:
        _recent.popleft()
    if len(_recent) >= _MAX_PER_MINUTE:
        raise HTTPException(status_code=429, detail="Too many requests.")
    _recent.append(now)


router = APIRouter(prefix="/thinkalong", tags=["thinkalong"], dependencies=[Depends(require_thinkalong_key)])


def _ticker(raw: str) -> str:
    t = raw.strip().upper()
    if not _TICKER_RE.match(t):
        raise HTTPException(status_code=400, detail="Invalid ticker.")
    return t


@router.get("/market-summary")
def market_summary(summary_date: date | None = None, db: Session = Depends(get_db)):
    result = build_market_summary(db, summary_date)
    if result is None:
        raise HTTPException(status_code=404, detail="No analyses stored for that day.")
    return result


@router.get("/tickers")
def analysed_tickers(days: int = 30, db: Session = Depends(get_db)):
    cutoff = date.today() - timedelta(days=min(max(days, 1), 365))
    rows = (
        db.query(StockAnalysis)
        .filter(StockAnalysis.analysis_date >= cutoff)
        .order_by(StockAnalysis.analysis_date.desc())
        .all()
    )
    seen: dict[str, dict] = {}
    for a in rows:
        seen.setdefault(a.ticker, {"ticker": a.ticker, "latest_date": str(a.analysis_date), "verdict": a.verdict})
    return sorted(seen.values(), key=lambda r: r["ticker"])


@router.get("/{ticker}/latest", response_model=StockAnalysisOut)
def latest(ticker: str, db: Session = Depends(get_db)):
    t = _ticker(ticker)
    analysis = (
        db.query(StockAnalysis).filter(StockAnalysis.ticker == t).order_by(StockAnalysis.analysis_date.desc()).first()
    )
    if not analysis:
        raise HTTPException(status_code=404, detail=f"No analysis stored for {t}.")
    return _with_horizon(analysis, _fetch_horizons({t}, db).get(t))


@router.get("/{ticker}/history", response_model=list[StockAnalysisOut])
def history(ticker: str, days: int = 30, db: Session = Depends(get_db)):
    t = _ticker(ticker)
    cutoff = date.today() - timedelta(days=min(max(days, 1), 365))
    rows = (
        db.query(StockAnalysis)
        .filter(StockAnalysis.ticker == t, StockAnalysis.analysis_date >= cutoff)
        .order_by(StockAnalysis.analysis_date.desc())
        .all()
    )
    horizon = _fetch_horizons({t}, db).get(t)
    return [_with_horizon(a, horizon) for a in rows]


@router.get("/{ticker}/memory")
def memory(ticker: str, db: Session = Depends(get_db)):
    t = _ticker(ticker)
    row = db.get(StockMemory, t)
    if not row or not row.memory_narrative:
        raise HTTPException(status_code=404, detail=f"No memory stored for {t}.")
    last: datetime | None = row.last_updated
    return {"ticker": t, "memory_narrative": row.memory_narrative, "last_updated": last.isoformat() if last else None}


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    ticker: str | None = None


@router.post("/ask")
async def ask(body: AskRequest, db: Session = Depends(get_db)):
    """Ask the app's assistant one question. Nothing is saved; the answer comes with its token use and cost."""
    ticker = _ticker(body.ticker) if body.ticker else None
    now = time.monotonic()
    while _recent_asks and now - _recent_asks[0] > 60:
        _recent_asks.popleft()
    if len(_recent_asks) >= _ASK_PER_MINUTE:
        raise HTTPException(status_code=429, detail="Too many questions.")
    _recent_asks.append(now)
    try:
        return await ask_once(db, body.question, ticker)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
