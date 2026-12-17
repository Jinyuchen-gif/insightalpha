"""Deterministic financial calculators for InsightAlpha Research.

Every number that appears in a DeepDive Report's Key Metrics table is produced here.
Agents are forbidden to do arithmetic; they call these functions.

Conventions
-----------
- Money inputs are in CNY millions unless stated otherwise.
- Ratios are returned as percentages (e.g. 12.34 means 12.34%).
- Rounding: half-up to 2 decimal places, applied once at the boundary (ROUND_HALF_UP,
  never banker's rounding), so results are reproducible across platforms.
- Missing/invalid inputs raise ValueError; the Quant Analyst records the metric as
  "unavailable" instead of guessing.
"""

from decimal import Decimal, ROUND_HALF_UP

TWO_PLACES = Decimal("0.01")


def _r2(x: float) -> float:
    """Round half-up to 2 decimals via Decimal for reproducibility."""
    return float(Decimal(str(x)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def cagr(first: float, last: float, years: int) -> float:
    """Compound annual growth rate, in percent."""
    if first <= 0 or last <= 0 or years < 1:
        raise ValueError("cagr requires positive values and years >= 1")
    return _r2(((last / first) ** (1.0 / years) - 1.0) * 100.0)


def margin(part: float, whole: float) -> float:
    """part / whole as a percentage (gross margin, net margin, ...)."""
    if whole <= 0:
        raise ValueError("margin requires a positive denominator")
    return _r2(part / whole * 100.0)


def dupont_roe(net_income: float, revenue: float, avg_assets: float, avg_equity: float) -> dict:
    """Three-factor DuPont decomposition of ROE.

    ROE = net margin x asset turnover x equity multiplier.
    Returns percentages for margin and ROE, raw turns/multiplier rounded to 2dp.
    The product of the three factors must reproduce ROE (checked in tests).
    """
    for name, v in {"revenue": revenue, "avg_assets": avg_assets, "avg_equity": avg_equity}.items():
        if v <= 0:
            raise ValueError(f"dupont_roe requires positive {name}")
    net_margin = net_income / revenue
    asset_turnover = revenue / avg_assets
    equity_multiplier = avg_assets / avg_equity
    roe = net_margin * asset_turnover * equity_multiplier
    return {
        "net_margin_pct": _r2(net_margin * 100.0),
        "asset_turnover": _r2(asset_turnover),
        "equity_multiplier": _r2(equity_multiplier),
        "roe_pct": _r2(roe * 100.0),
    }


def free_cash_flow(operating_cf: float, capex: float) -> float:
    """FCF = operating cash flow - capital expenditure (CNY millions)."""
    return _r2(operating_cf - capex)


def pe_ratio(price: float, net_income: float, shares: float) -> float:
    """Price / earnings per share. shares in millions, net_income in CNY millions."""
    if net_income <= 0 or shares <= 0 or price <= 0:
        raise ValueError("pe_ratio requires positive price, earnings, share count")
    eps = net_income / shares
    return _r2(price / eps)


def pb_ratio(price: float, equity: float, shares: float) -> float:
    """Price / book value per share."""
    if equity <= 0 or shares <= 0 or price <= 0:
        raise ValueError("pb_ratio requires positive price, equity, share count")
    bvps = equity / shares
    return _r2(price / bvps)


def ps_ratio(price: float, revenue: float, shares: float) -> float:
    """Price / sales per share."""
    if revenue <= 0 or shares <= 0 or price <= 0:
        raise ValueError("ps_ratio requires positive price, revenue, share count")
    sps = revenue / shares
    return _r2(price / sps)


def dcf_lite(fcf: float, growth_stage1: float, years_stage1: int,
             growth_terminal: float, discount: float, shares: float) -> float:
    """Transparent 2-stage DCF per share.

    Stage 1: FCF grows at growth_stage1 for years_stage1 years.
    Stage 2: Gordon growth at growth_terminal (must be < discount).
    Rates are percentages (e.g. 8.0 = 8%). Returns CNY per share, rounded 2dp.
    """
    if fcf <= 0 or shares <= 0:
        raise ValueError("dcf_lite requires positive fcf and share count")
    if not 0 < growth_terminal < discount:
        raise ValueError("terminal growth must be in (0, discount rate)")
    g1, gt, d = growth_stage1 / 100.0, growth_terminal / 100.0, discount / 100.0

    pv = 0.0
    f = fcf
    for _ in range(years_stage1):
        f *= (1.0 + g1)
        pv += f / ((1.0 + d) ** (_ + 1))
    terminal = f * (1.0 + gt) / (d - gt)
    pv += terminal / ((1.0 + d) ** years_stage1)
    return _r2(pv / shares)
