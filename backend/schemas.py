from datetime import date, datetime
from typing import Optional
from pydantic import BaseModel


class TokenVerifyRequest(BaseModel):
    id_token: str


class UserOut(BaseModel):
    email: str
    name: Optional[str]
    tier: str
    is_admin: bool
    tokens_used: int
    portfolio_size: Optional[float] = None

    class Config:
        from_attributes = True


class UserUpdate(BaseModel):
    portfolio_size: Optional[float] = None


class WatchlistAddRequest(BaseModel):
    ticker: str
    company_name: Optional[str] = None
    sector: Optional[str] = None
    is_leveraged: bool = False


class WatchlistItemOut(BaseModel):
    id: str
    ticker: str
    company_name: Optional[str]
    sector: Optional[str]
    is_leveraged: bool
    shares: Optional[float] = None
    avg_cost: Optional[float] = None
    added_at: datetime

    class Config:
        from_attributes = True


class StockAnalysisOut(BaseModel):
    id: str
    ticker: str
    analysis_date: date
    current_price: Optional[float]
    prev_close: Optional[float]
    day_change_pct: Optional[float]
    week_52_high: Optional[float]
    week_52_low: Optional[float]
    range_position_pct: Optional[float]
    volume: Optional[int]
    avg_volume: Optional[int]
    ma_50: Optional[float]
    ma_200: Optional[float]
    rsi: Optional[float]
    analyst_consensus: Optional[str]
    analyst_count: Optional[int]
    target_price_mean: Optional[float]
    target_price_high: Optional[float] = None
    target_price_low: Optional[float] = None
    pe_trailing: Optional[float]
    pe_forward: Optional[float]
    revenue_growth: Optional[float]
    earnings_growth: Optional[float]
    profit_margin: Optional[float]
    debt_to_equity: Optional[float]
    free_cashflow: Optional[float]
    return_on_equity: Optional[float]
    beta: Optional[float]
    short_float_pct: Optional[float]
    short_ratio: Optional[float]
    inst_ownership_pct: Optional[float]
    insider_ownership_pct: Optional[float]
    sp500_day_chg: Optional[float] = None
    sector_etf: Optional[str] = None
    sector_day_chg: Optional[float] = None
    relative_strength_1d: Optional[float] = None
    sp500_52w_change: Optional[float]
    stock_52w_change: Optional[float]
    sp500_5y_change: Optional[float] = None
    stock_5y_change: Optional[float] = None
    dividend_yield: Optional[float]
    market_cap: Optional[float]
    sector: Optional[str]
    industry: Optional[str]
    verdict: Optional[str]
    entry_target: Optional[float]
    exit_target: Optional[float]
    stop_loss: Optional[float]
    hold_period: Optional[str]
    reasoning: Optional[str]
    conviction_score: Optional[int]
    risk_level: Optional[str]
    confidence: Optional[str]
    bull_case: Optional[str]
    bear_case: Optional[str]
    thesis_invalidation: Optional[str]
    news_summary: Optional[str]
    events_json: Optional[str]
    ripple_analysis: Optional[str]
    is_important_day: Optional[bool]
    importance_reason: Optional[str]
    entry_quality: Optional[str]
    hold_and_forget_rating: Optional[str]
    position_size_pct: Optional[str]
    scenario_bull: Optional[str]
    scenario_base: Optional[str]
    scenario_bear: Optional[str]
    scenario_bull_pct: Optional[float]
    scenario_base_pct: Optional[float]
    scenario_bear_pct: Optional[float]
    scenario_bull_prob: Optional[int]
    scenario_base_prob: Optional[int]
    scenario_bear_prob: Optional[int]
    dont_panic_note: Optional[str]
    signal_convergence_score: Optional[int]
    convergence_details: Optional[str]
    verdict_a: Optional[str] = None
    verdict_b: Optional[str] = None
    verdict_agreement: Optional[bool] = None
    split_reason: Optional[str] = None
    tokens_input: Optional[int] = None
    tokens_output: Optional[int] = None
    tokens_cache_read: Optional[int] = None
    tokens_cache_write: Optional[int] = None
    cost_usd: Optional[float] = None
    reasoning_simple: Optional[str] = None
    bull_case_simple: Optional[str] = None
    bear_case_simple: Optional[str] = None
    thesis_invalidation_simple: Optional[str] = None
    news_summary_simple: Optional[str] = None
    time_horizon_fit: Optional[str] = None
    time_horizon_reasoning: Optional[str] = None
    time_horizon_last_computed: Optional[date] = None
    created_at: datetime

    class Config:
        from_attributes = True


class StockReportOut(BaseModel):
    id: str
    ticker: str
    report_date: date
    content: str
    analyses_count: Optional[int] = None
    created_at: datetime

    class Config:
        from_attributes = True


class DigestItem(BaseModel):
    ticker: str
    company_name: Optional[str]
    is_leveraged: bool
    shares: Optional[float] = None
    avg_cost: Optional[float] = None
    analysis: Optional[StockAnalysisOut]
    has_unread: bool = False
    change_summary: Optional[str] = None
    days_since_read: Optional[int] = None
    close_5d: Optional[list[float]] = None
    analysis_disabled: bool = False


class PortfolioPositionRequest(BaseModel):
    shares: float
    avg_cost: Optional[float] = None


class ImportPreviewItem(BaseModel):
    ticker: str
    shares: float
    avg_cost: Optional[float] = None
    company_name: Optional[str] = None


class ImportApplyRequest(BaseModel):
    positions: list[ImportPreviewItem]


class CopilotDecisionRequest(BaseModel):
    analysis_id: str
    ticker: str
    decision: str          # "approve" | "skip" | "override"
    override_action: Optional[str] = None
    override_price: Optional[float] = None


class SimulationTradeOut(BaseModel):
    id: str
    ticker: str
    action: str
    price: float
    shares: float
    trade_date: datetime
    reasoning: Optional[str]

    class Config:
        from_attributes = True


class SimulationPortfolioOut(BaseModel):
    id: str
    ticker: str
    shares: float
    entry_price: Optional[float]
    entry_date: Optional[datetime]
    status: str
    virtual_cash: float

    class Config:
        from_attributes = True


class ConversationCreate(BaseModel):
    ticker: Optional[str] = None
    title: Optional[str] = None


class ConversationOut(BaseModel):
    id: str
    ticker: Optional[str]
    title: Optional[str]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class SendMessageRequest(BaseModel):
    content: str
    user_email: str
    id_token: str


class ImportantFlag(BaseModel):
    ticker: str
    verdict: str
    importance_reason: Optional[str] = None


class ReportDayOut(BaseModel):
    report_date: str
    analyzed_count: int
    total_watchlist: int
    by_verdict: dict[str, list[str]]
    important_flags: list[ImportantFlag]


class IngestSnapshotRequest(BaseModel):
    ticker: str
    cache_date: date
    info_json: Optional[str] = None       # yf.Ticker.info as JSON string
    history_json: Optional[str] = None    # 1-year daily OHLCV as JSON string
    news_json: Optional[str] = None       # raw news list as JSON string
    calendar_json: Optional[str] = None   # earnings calendar as JSON string


class CorrelationPair(BaseModel):
    ticker_a: str
    ticker_b: str
    corr_30d: Optional[float] = None
    corr_90d: Optional[float] = None
    corr_180d: Optional[float] = None
    p_value_90d: Optional[float] = None
    significant: bool = False


class IngestCorrelationsRequest(BaseModel):
    computed_date: date
    pairs: list[CorrelationPair]


class IngestAnalysisRequest(BaseModel):
    ticker: str
    analysis_date: date
    current_price: Optional[float] = None
    price_change_pct: Optional[float] = None
    week52_high: Optional[float] = None
    week52_low: Optional[float] = None
    week52_position_pct: Optional[float] = None
    ma50: Optional[float] = None
    ma200: Optional[float] = None
    rsi: Optional[float] = None
    support_20d: Optional[float] = None
    resistance_20d: Optional[float] = None
    pivot_point: Optional[float] = None
    pivot_r1: Optional[float] = None
    pivot_s1: Optional[float] = None
    sp500_day_chg: Optional[float] = None
    sector_etf: Optional[str] = None
    sector_day_chg: Optional[float] = None
    relative_strength_1d: Optional[float] = None
    fh_price: Optional[float] = None
    fh_analyst_consensus: Optional[str] = None
    data_conflicts: Optional[str] = None
    analyst_consensus: Optional[str] = None
    analyst_count: Optional[int] = None
    analyst_upside_pct: Optional[float] = None
    target_price_mean: Optional[float] = None
    target_price_high: Optional[float] = None
    target_price_low: Optional[float] = None
    pe_trailing: Optional[float] = None
    pe_forward: Optional[float] = None
    revenue_growth: Optional[float] = None
    earnings_growth: Optional[float] = None
    profit_margin: Optional[float] = None
    debt_to_equity: Optional[float] = None
    free_cashflow: Optional[float] = None
    return_on_equity: Optional[float] = None
    beta: Optional[float] = None
    short_float_pct: Optional[float] = None
    short_ratio: Optional[float] = None
    inst_ownership_pct: Optional[float] = None
    insider_ownership_pct: Optional[float] = None
    sp500_52w_change: Optional[float] = None
    stock_52w_change: Optional[float] = None
    sp500_5y_change: Optional[float] = None
    stock_5y_change: Optional[float] = None
    dividend_yield: Optional[float] = None
    market_cap: Optional[float] = None
    sector: Optional[str] = None
    industry: Optional[str] = None
    verdict: str
    entry_target: Optional[float] = None
    exit_target: Optional[float] = None
    stop_loss: Optional[float] = None
    hold_period: Optional[str] = None
    reasoning: Optional[str] = None
    conviction_score: Optional[int] = None
    conviction_score_raw: Optional[int] = None
    risk_level: Optional[str] = None
    confidence: Optional[str] = None
    bull_case: Optional[str] = None
    bear_case: Optional[str] = None
    thesis_invalidation: Optional[str] = None
    news_summary: Optional[str] = None
    ripple_analysis: Optional[str] = None
    is_important_day: bool = False
    importance_reason: Optional[str] = None
    entry_quality: Optional[str] = None
    hold_and_forget_rating: Optional[str] = None
    position_size_pct: Optional[str] = None
    scenario_bull: Optional[str] = None
    scenario_base: Optional[str] = None
    scenario_bear: Optional[str] = None
    scenario_bull_pct: Optional[float] = None
    scenario_base_pct: Optional[float] = None
    scenario_bear_pct: Optional[float] = None
    scenario_bull_prob: Optional[int] = None
    scenario_base_prob: Optional[int] = None
    scenario_bear_prob: Optional[int] = None
    dont_panic_note: Optional[str] = None
    signal_convergence_score: Optional[int] = None
    convergence_details: Optional[str] = None
    earnings_date: Optional[str] = None
    verdict_a: Optional[str] = None
    verdict_b: Optional[str] = None
    verdict_agreement: Optional[bool] = None
    split_reason: Optional[str] = None
    # Gemini Verdict B's own usage_metadata — the only step in the nightly pipeline that's a
    # scripted API call rather than the orchestrating agent's own reasoning, so it's the only
    # one with a real usage object to report. Cost is computed server-side from these raw
    # counts (routers/jobs.py) rather than trusting the agent to also do that arithmetic.
    gemini_tokens_input: Optional[int] = None
    gemini_tokens_output: Optional[int] = None
    gemini_model: Optional[str] = None


class IngestHorizonRequest(BaseModel):
    """POST /jobs/ingest-horizon — .github/workflows/horizon-weekly.yml only calls this
    for tickers should_recompute_horizon.py flagged; on reuse weeks it simply doesn't
    call it at all, since TickerHorizon is ticker-keyed and the existing row already
    holds the right value (no daily-row carry-forward needed, unlike the old design)."""
    ticker: str
    computed_date: date
    time_horizon_fit: str
    time_horizon_reasoning: Optional[str] = None
    analyst_consensus: Optional[str] = None
    pe_forward: Optional[float] = None
    revenue_growth: Optional[float] = None
    earnings_growth: Optional[float] = None
    profit_margin: Optional[float] = None
    debt_to_equity: Optional[float] = None
    market_cap: Optional[float] = None
    revenue_growth_trend: Optional[str] = None
    earnings_growth_trend: Optional[str] = None
    margin_trend_recent: Optional[str] = None
    inst_ownership_trend: Optional[str] = None
    insider_ownership_trend: Optional[str] = None
    revenue_cagr_3y: Optional[float] = None
    margin_trend_3y: Optional[str] = None
    interest_coverage_ratio: Optional[float] = None
    analyst_rating_changes_90d: Optional[int] = None


class FeedbackCreate(BaseModel):
    message: str


class FeedbackOut(BaseModel):
    id: str
    user_email: str
    message: str
    created_at: datetime

    class Config:
        from_attributes = True


class TickerControlOut(BaseModel):
    ticker: str
    analysis_enabled: bool
    disabled_by: Optional[str] = None
    disabled_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class TickerControlUpdate(BaseModel):
    analysis_enabled: bool


class AdminUserOut(BaseModel):
    email: str
    name: Optional[str]
    tier: str
    is_admin: bool
    tokens_used: int
    created_at: Optional[datetime] = None
    tickers: list[str]

    class Config:
        from_attributes = True


class AdminUserUpdate(BaseModel):
    is_admin: Optional[bool] = None
    tier: Optional[str] = None


class AdminNightlyCostOut(BaseModel):
    ticker: str
    analysis_date: date
    gemini_tokens_input: Optional[int] = None
    gemini_tokens_output: Optional[int] = None
    gemini_cost_usd: Optional[float] = None
    simple_fields_tokens_input: Optional[int] = None
    simple_fields_tokens_output: Optional[int] = None
    simple_fields_cost_usd: Optional[float] = None


class IngestPositionCallRequest(BaseModel):
    ticker: str
    call_date: date
    situation: str
    price: float
    change_21d_pct: Optional[float] = None
    change_63d_pct: Optional[float] = None
    off_high_63d_pct: Optional[float] = None
    analyst_upside_pct: Optional[float] = None
    track_cases: Optional[int] = None
    track_hits: Optional[int] = None
    carry: bool = False
    category_a: Optional[str] = None
    one_liner_a: Optional[str] = None
    findings_a: Optional[str] = None
    category_b: Optional[str] = None
    one_liner_b: Optional[str] = None
