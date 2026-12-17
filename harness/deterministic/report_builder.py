"""Deterministic report_data.json builder — the single source of truth for the BB report.

The BB-style report is rendered from *structured data*, not free-form Markdown. This
module turns the data pack + computed metrics + agent judgments (bull/bear/DD/track/
whatif) into the canonical ``report_data.json`` consumed by ``render_report.py``.

Schema (report_data.json)
-------------------------
meta          : ticker, company, sector, rating, target_price, current_price, upside,
                market_cap, price_date, currency, w52_high, w52_low
thesis        : [{conclusion, evidence, citation, confidence}]
financial_summary: {years, revenue, yoy, eps, pe, ev_ebitda, roe, fcf_yield, cagr,
                gross_margin, net_margin, fcf}  (A/E markers embedded per-year)
valuation     : {football_field:[{method,low,mid,high}], wacc_x_g:{rows,cols,matrix},
                sensitivity:[{growth,discount,value}]}
catalysts     : [{title, detail, horizon}]
risks         : {upside:[...], downside:[...]}
citations     : [{id, source, note}]
charts        : inline SVG fragments (football field, heatmap, revenue mix, margin
                trend, pe band)
whatif_model  : the whatif_calc model dict (embedded for the §What-If section)
disclaimer    : text
generated_at  : ISO timestamp

No LLM is called here. All arithmetic delegates to finance_calc / whatif_calc /
trust_calc. The writer's *prose* is restricted to thesis bullets and catalyst/risk
one-liners, which are produced deterministically from the metrics (see _thesis()).
"""

import datetime
import json

from harness.deterministic import finance_calc as fc
from harness.deterministic import whatif_calc as wc
from harness.deterministic import trust_calc as tc

# BB ratings vocabulary (synthetic, for illustration only).
RATING_DEFS = [
    ("Overweight", "预期未来 12 个月跑赢基准指数 ≥10%"),
    ("Neutral", "预期未来 12 个月跑赢/跑输基准指数 <±10%"),
    ("Underweight", "预期未来 12 个月跑输基准指数 ≥10%"),
]

DISCLAIMER = (
    "本报告由 InsightAlpha Research 的多智能体团队基于**合成样本数据**生成，"
    "所有数字均为演示性、非真实披露数据，不构成任何投资建议。"
)


def _fmt_money(v):
    return f"{v:,.0f}"


def _sign(v):
    return "+" if v >= 0 else "-"


def _year_over_year(series: dict, years: list) -> list:
    """Return [(year, yoy_pct)] with the first year having yoy=None."""
    out = []
    for i, y in enumerate(years):
        if i == 0:
            out.append((y, None))
        else:
            prev = series[years[i - 1]]
            cur = series[y]
            out.append((y, fc._r2((cur - prev) / prev * 100.0) if prev else None))
    return out


def build_report_data(data_pack: dict, metrics: dict, agents: dict) -> dict:
    """Assemble the full report_data.json from deterministic inputs.

    agents: {"debate": {...}, "due_diligence": {...}, "management_track": {...},
             "what_if": {...}}
    """
    pack = data_pack
    ticker = pack["ticker"]
    company = pack["company"]
    years = sorted(pack["financials"].keys())
    latest = years[-1]
    f = pack["financials"][latest]
    market = pack["market"]
    biz = pack.get("business", {})
    comp = pack.get("competitors", {})
    dcf_a = pack.get("dcf_assumptions", {})
    shares = market["shares_outstanding"]
    price = market["price"]

    # --- derived numbers ------------------------------------------------- #
    rev = {y: pack["financials"][y]["revenue"] for y in years}
    ni = {y: pack["financials"][y]["net_income"] for y in years}
    gm = metrics["gross_margin_series"]
    nm = metrics["net_margin_series"]
    roe_s = metrics["roe_series"]
    fcf_s = metrics["fcf_series"]
    dcf_value = metrics["dcf_value"]
    revenue_cagr = metrics["revenue_cagr"]
    pe = metrics["pe"]
    eps = fc._r2(f["net_income"] / shares)
    fcf_yield = fc._r2(metrics["fcf_latest"] / (price * shares) * 100.0)
    market_cap = price * shares  # CNY millions
    upside = fc._r2((dcf_value / price - 1.0) * 100.0)
    rating = "Overweight" if upside > 10 else ("Neutral" if upside > -10 else "Underweight")

    # 52-week range (synthetic ±20% around current price)
    w52_high = fc._r2(price * 1.20)
    w52_low = fc._r2(price * 0.80)

    # --- meta ------------------------------------------------------------- #
    meta = {
        "ticker": ticker,
        "company": company,
        "sector": biz.get("industry", "Consumer Staples — Beverages"),
        "rating": rating,
        "target_price": dcf_value,
        "current_price": price,
        "upside_pct": upside,
        "market_cap": market_cap,
        "price_date": market["price_date"],
        "currency": "CNY",
        "w52_high": w52_high,
        "w52_low": w52_low,
        "analyst": "InsightAlpha Research (multi-agent)",
        "ticker_abbrev": f"{ticker}",
    }

    # --- financial summary (A/E: Actual / Estimate) ---------------------- #
    # For the synthetic pack, the latest year is "A" (actual) and one forward
    # year is "E" (estimate, derived from guidance + CAGR).
    fwd_revenue = fc._r2(f["revenue"] * (1 + revenue_cagr / 100.0))
    fwd_ni = fc._r2(f["net_income"] * (1 + revenue_cagr / 100.0))
    fwd_eps = fc._r2(fwd_ni / shares)
    rev_yoy = _year_over_year(rev, years)
    ni_yoy = _year_over_year(ni, years)

    fin_rows = []
    for i, y in enumerate(years):
        fin_rows.append({
            "year": y,
            "tag": "A",  # historical actual
            "revenue": rev[y],
            "revenue_yoy": rev_yoy[i][1],
            "eps": fc._r2(ni[y] / shares),
            "gross_margin": gm[y],
            "net_margin": nm[y],
            "roe": roe_s[y],
            "fcf": fcf_s[y],
        })
    # forward estimate year
    fin_rows.append({
        "year": f"{int(latest) + 1}E",
        "tag": "E",
        "revenue": fwd_revenue,
        "revenue_yoy": revenue_cagr,
        "eps": fwd_eps,
        "gross_margin": gm[latest],  # assume stable
        "net_margin": nm[latest],
        "roe": roe_s[latest],
        "fcf": fc._r2(fcf_s[latest] * (1 + revenue_cagr / 100.0)),
    })

    financial_summary = {
        "years": years,
        "currency": "CNY mn",
        "rows": fin_rows,
        "pe": pe,
        "pb": metrics["pb"],
        "ps": metrics["ps"],
        "ev_ebitda": None,  # synthetic pack lacks EV/EBITDA; shown as n/a
        "fcf_yield": fcf_yield,
        "revenue_cagr": revenue_cagr,
        "roe_latest": metrics["roe_latest"],
        "fcf_latest": metrics["fcf_latest"],
    }

    # --- thesis (结论先行 + 证据 + 引用 + 置信度) --------------------------- #
    thesis = _build_thesis(metrics, pack, dcf_value, upside, rating)

    # --- valuation -------------------------------------------------------- #
    # football field: DCF, P/E, P/B, P/S implied values
    pe_target = fc._r2(eps * 24.0)   # synthetic 24x target P/E
    pb_target = fc._r2((f["equity"] / shares) * 6.5)
    ps_target = fc._r2((f["revenue"] / shares) * 10.0)
    football = [
        {"method": "DCF (两阶段)", "low": fc._r2(dcf_value * 0.85),
         "mid": dcf_value, "high": fc._r2(dcf_value * 1.15)},
        {"method": "P/E (24x 目标)", "low": fc._r2(eps * 20.0),
         "mid": pe_target, "high": fc._r2(eps * 28.0)},
        {"method": "P/B (6.5x)", "low": fc._r2((f["equity"] / shares) * 5.0),
         "mid": pb_target, "high": fc._r2((f["equity"] / shares) * 8.0)},
        {"method": "P/S (10x)", "low": fc._r2((f["revenue"] / shares) * 8.0),
         "mid": ps_target, "high": fc._r2((f["revenue"] / shares) * 12.0)},
    ]

    # WACC×g sensitivity (fair value per share)
    g1 = dcf_a.get("growth_stage1", 8.0)
    dr = dcf_a.get("discount", 9.0)
    gt = dcf_a.get("growth_terminal", 2.5)
    y1 = dcf_a.get("years_stage1", 5)
    wacc_cols = [dr - 1.5, dr, dr + 1.5]
    g_rows = [g1 - 2.0, g1, g1 + 2.0]
    matrix = []
    for g in g_rows:
        row = []
        for d in wacc_cols:
            row.append(fc._r2(fc.dcf_lite(metrics["fcf_latest"], g, y1, gt, d, shares)))
        matrix.append(row)
    wacc_x_g = {
        "label_rows": [f"{g:.1f}%" for g in g_rows],
        "label_cols": [f"{d:.1f}%" for d in wacc_cols],
        "row_axis": "永续/阶段增速 g",
        "col_axis": "折现率 WACC",
        "matrix": matrix,
        "base": dcf_value,
    }

    valuation = {
        "football_field": football,
        "wacc_x_g": wacc_x_g,
        "dcf_assumptions": {
            "fcf_latest": metrics["fcf_latest"],
            "growth_stage1": g1, "years_stage1": y1,
            "growth_terminal": gt, "discount": dr, "shares": shares,
        },
        "peers": {
            "pe": metrics["peer_pe"], "pb": metrics["peer_pb"],
        },
    }

    # --- catalysts & risks ------------------------------------------------ #
    catalysts = _build_catalysts(biz, pack, revenue_cagr)
    risks = _build_risks(pack, metrics, comp, biz)

    # --- citations -------------------------------------------------------- #
    citations = _build_citations(pack)

    # --- whatif model (embedded) ----------------------------------------- #
    whatif_model = agents.get("what_if", {}).get("model", {})

    # --- charts (inline SVG) --------------------------------------------- #
    charts = _build_charts(metrics, pack, football, wacc_x_g, valuation)

    return {
        "meta": meta,
        "thesis": thesis,
        "financial_summary": financial_summary,
        "valuation": valuation,
        "catalysts": catalysts,
        "risks": risks,
        "citations": citations,
        "charts": charts,
        "whatif_model": whatif_model,
        "rating_defs": RATING_DEFS,
        "disclaimer": DISCLAIMER,
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }


# --------------------------------------------------------------------------- #
# Deterministic prose builders (结论先行 + 数据 + 引用 + 风险/反方 + 决策含义)
# --------------------------------------------------------------------------- #

def _build_thesis(metrics, pack, dcf_value, upside, rating):
    years = sorted(pack["financials"].keys())
    latest = years[-1]
    f = pack["financials"][latest]
    dup = metrics["dupont"]
    cur = pack.get("currency", "CNY millions")
    c1 = {
        "conclusion": (
            f"营收在 {years[0]}–{latest} 年复合增速 {metrics['revenue_cagr']:.2f}%，"
            f"最新年度 ROE {metrics['roe_latest']:.2f}%（净利率 {dup['net_margin_pct']:.2f}%"
            f" × 周转 {dup['asset_turnover']:.2f} × 杠杆 {dup['equity_multiplier']:.2f}）。"),
        "evidence": f"revenue CAGR={metrics['revenue_cagr']}%, ROE={metrics['roe_latest']}%",
        "citation": "C1", "confidence": 0.90,
    }
    c2 = {
        "conclusion": (
            f"盈利能力结构性占优：最新毛利率 {metrics['gross_margin_latest']:.2f}%、"
            f"净利率 {metrics['net_margin_latest']:.2f}%，源于稀缺原产地供给与超高端定价权。"),
        "evidence": f"gross_margin={metrics['gross_margin_latest']}%, net_margin={metrics['net_margin_latest']}%",
        "citation": "C2", "confidence": 0.85,
    }
    c3 = {
        "conclusion": (
            f"自由现金流 {metrics['fcf_latest']:,.0f} {cur} 支撑内生增长，"
            f"FCF 收益率 {metrics['fcf_latest']/(pack['market']['price']*pack['market']['shares_outstanding'])*100:.1f}%。"),
        "evidence": f"FCF={metrics['fcf_latest']} (CNY mn)",
        "citation": "C3", "confidence": 0.80,
    }
    c4 = {
        "conclusion": (
            f"两阶段 DCF-lite 公允价值 {dcf_value:.2f} CNY/股，相对现价"
            f"{pack['market']['price']:,.2f} 隐含上行 {upside:.1f}%，评级 {rating}。"),
        "evidence": f"dcf={dcf_value}, upside={upside}%",
        "citation": "C4", "confidence": 0.70,
        "counter": ("公允价值对永续增速与折现率高度敏感（见 WACC×g 矩阵）；"
                    "若终端增速下修或折现率上修，上行空间可能收窄甚至转负。"),
    }
    return [c1, c2, c3, c4]


def _build_catalysts(biz, pack, revenue_cagr):
    return [
        {"title": "直销渠道占比提升（i-Moutai）",
         "detail": f"直销占比 {biz.get('channel_mix', {}).get('Direct', 0.44)*100:.0f}% 持续提升，"
                   "渠道利润留存与毛利率同步改善。",
         "horizon": "未来 12–24 个月"},
        {"title": "超高端产品放量",
         "detail": "旗舰线与 1935 系列贡献主要增量，量价齐升支撑营收增速。",
         "horizon": "未来 12 个月"},
        {"title": "提价预期",
         "detail": f"在营收 CAGR {revenue_cagr:.2f}% 基础上，出厂价上移是核心上行催化剂。",
         "horizon": "事件驱动"},
    ]


def _build_risks(pack, metrics, comp, biz):
    company = comp.get("Company", {})
    upside = [
        {"title": "超预期提价", "detail": "出厂价上调幅度与节奏超市场预期，毛利率进一步上移。"},
        {"title": "直销放量超预期", "detail": "i-Moutai GMV 加速，渠道库存风险下降。"},
    ]
    downside = [
        {"title": "渠道库存风险",
         "detail": f"批发占比 {biz.get('channel_mix', {}).get('Wholesale', 0.41)*100:.0f}%，"
                   "去库存可能扰动 1–2 个季度动销。"},
        {"title": "政策/禁奢风险",
         "detail": "监管或税收政策变化可能压缩高端白酒定价空间与毛利。"},
        {"title": "估值敏感性",
         "detail": "DCF 公允价值对折现率、永续增速高度敏感（见估值章节敏感性矩阵）。"},
        {"title": "样本数据警示",
         "detail": "全部数字为合成样本，仅用于原型演示，不代表真实公司。"},
    ]
    return {"upside": upside, "downside": downside}


def _build_citations(pack):
    years = sorted(pack["financials"].keys())
    return [
        {"id": "C1", "source": "公司年度报告（合成）", "note": f"{years[0]}–{years[-1]} 营收与 ROE"},
        {"id": "C2", "source": "行业数据（合成）", "note": "高端白酒毛利率对标"},
        {"id": "C3", "source": "现金流表（合成）", "note": "经营现金流与资本开支"},
        {"id": "C4", "source": "InsightAlpha DCF-lite 模型", "note": "两阶段 DCF，参数见估值章节"},
        {"id": "C5", "source": "同业对比（合成）", "note": "Wuliangye / Luzhou Laojiao / Shanxi Fenjiu"},
    ]


# --------------------------------------------------------------------------- #
# Inline SVG chart builders (offline-renderable, PDF-printable)
# --------------------------------------------------------------------------- #

def _svg_frame(w, h, inner):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
            f'role="img" width="100%" style="max-width:{w}px;height:auto;">{inner}</svg>')


def _bar_row(x, y, w, h, color, label, val_txt, val_x):
    """Horizontal bar with a label on the left and value on the right."""
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="2" fill="{color}"/>'
            f'<text x="{x - 8}" y="{y + h/2 + 4}" text-anchor="end" font-size="12" fill="#1a1d21">{label}</text>'
            f'<text x="{val_x}" y="{y + h/2 + 4}" text-anchor="start" font-size="11" fill="#6b7280">{val_txt}</text>')


def football_field_chart(football, price):
    """Horizontal range chart (football field) showing each method's low-mid-high."""
    methods = football
    n = len(methods)
    W, H = 680, 60 + n * 54
    # compute value domain
    vals = [price] + [x for m in methods for x in (m["low"], m["mid"], m["high"])]
    vmin, vmax = min(vals) * 0.9, max(vals) * 1.1
    plot_x = 150
    plot_w = W - plot_x - 70
    def xmap(v):
        return plot_x + (v - vmin) / (vmax - vmin) * plot_w
    body = []
    top = 40
    for i, m in enumerate(methods):
        y = top + i * 54
        x0, x1 = xmap(m["low"]), xmap(m["high"])
        xmid = xmap(m["mid"])
        body.append(f'<rect x="{x0}" y="{y}" width="{x1 - x0}" height="22" fill="#c7d2fe" rx="3"/>')
        body.append(f'<rect x="{xmid - 1.5}" y="{y - 3}" width="3" height="28" fill="#2563eb"/>')
        body.append(f'<text x="{plot_x - 8}" y="{y + 15}" text-anchor="end" font-size="12" fill="#1a1d21">{m["method"]}</text>')
        body.append(f'<text x="{x1 + 6}" y="{y + 15}" font-size="11" fill="#6b7280">{m["low"]:.0f}–{m["high"]:.0f}</text>')
    # current price line
    xp = xmap(price)
    body.append(f'<line x1="{xp}" y1="{top - 8}" x2="{xp}" y2="{top + (n-1)*54 + 22}" stroke="#dc2626" stroke-width="1.5" stroke-dasharray="4 3"/>')
    body.append(f'<text x="{xp}" y="{top - 12}" text-anchor="middle" font-size="11" fill="#dc2626" font-weight="600">现价 {price:,.0f}</text>')
    # x axis ticks
    for v in [vmin, (vmin + vmax) / 2, vmax]:
        body.append(f'<text x="{xmap(v)}" y="{H - 10}" text-anchor="middle" font-size="10" fill="#9ca3af">{v:,.0f}</text>')
    body.append(f'<text x="{plot_x + plot_w/2}" y="{H - 30}" text-anchor="middle" font-size="10" fill="#9ca3af">CNY/股</text>')
    return _svg_frame(W, H, "".join(body))


def wacc_heatmap_chart(wacc_x_g):
    """WACC×g heatmap: rows = g, cols = WACC, cells colored by fair value."""
    rows = wacc_x_g["label_rows"]
    cols = wacc_x_g["label_cols"]
    matrix = wacc_x_g["matrix"]
    base = wacc_x_g["base"]
    # color scale: value relative to base -> blue (low) to red (high)
    flat = [c for r in matrix for c in r]
    vmin, vmax = min(flat), max(flat)
    def color(v):
        t = (v - vmin) / (vmax - vmin) if vmax > vmin else 0.5
        # interpolate #dbeafe -> #2563eb -> #dc2626
        if t < 0.5:
            k = t / 0.5
            r = int(219 + (37 - 219) * k); g = int(234 + (99 - 234) * k); b = int(254 + (235 - 254) * k)
        else:
            k = (t - 0.5) / 0.5
            r = int(37 + (220 - 37) * k); g = int(99 + (38 - 99) * k); b = int(235 + (38 - 235) * k)
        return f"rgb({r},{g},{b})"
    cell_w, cell_h = 110, 46
    label_w = 60
    W = label_w + len(cols) * cell_w + 30
    H = 60 + len(rows) * cell_h + 40
    body = []
    # col headers
    for j, c in enumerate(cols):
        body.append(f'<text x="{label_w + j*cell_w + cell_w/2}" y="30" text-anchor="middle" font-size="12" fill="#1a1d21">WACC {c}</text>')
    for i, r in enumerate(rows):
        y = 50 + i * cell_h
        body.append(f'<text x="{label_w - 8}" y="{y + cell_h/2 + 4}" text-anchor="end" font-size="12" fill="#1a1d21">g={r}</text>')
        for j, v in enumerate(matrix[i]):
            x = label_w + j * cell_w
            body.append(f'<rect x="{x}" y="{y}" width="{cell_w - 4}" height="{cell_h - 4}" rx="4" fill="{color(v)}"/>')
            txt = "#ffffff" if (v - vmin) / (vmax - vmin) > 0.6 else "#1a1d21"
            body.append(f'<text x="{x + (cell_w-4)/2}" y="{y + (cell_h-4)/2 + 4}" text-anchor="middle" font-size="12" font-weight="600" fill="{txt}">{v:,.0f}</text>')
    body.append(f'<text x="{label_w + len(cols)*cell_w/2}" y="{H - 8}" text-anchor="middle" font-size="11" fill="#6b7280">公允价值（CNY/股），基准 {base:,.0f}</text>')
    return _svg_frame(W, H, "".join(body))


def revenue_mix_chart(segments):
    """Donut chart of revenue mix by segment."""
    labels = list(segments.keys())
    vals = list(segments.values())
    total = sum(vals)
    colors = ["#1d4ed8", "#2563eb", "#60a5fa", "#93c5fd", "#bfdbfe"]
    cx, cy, r0, r1 = 160, 160, 70, 110
    body = []
    a = -90.0
    for i, v in enumerate(vals):
        sweep = v / total * 360.0
        x0 = cx + r1 * _cos(a); y0 = cy + r1 * _sin(a)
        x1 = cx + r1 * _cos(a + sweep); y1 = cy + r1 * _sin(a + sweep)
        large = 1 if sweep > 180 else 0
        body.append(f'<path d="M {cx} {cy} L {x0:.1f} {y0:.1f} A {r1} {r1} 0 {large} 1 {x1:.1f} {y1:.1f} Z" fill="{colors[i % len(colors)]}" stroke="#fff" stroke-width="2"/>')
        a += sweep
    # inner hole text
    body.append(f'<text x="{cx}" y="{cy - 4}" text-anchor="middle" font-size="20" font-weight="700" fill="#1a1d21">100%</text>')
    body.append(f'<text x="{cx}" y="{cy + 18}" text-anchor="middle" font-size="12" fill="#6b7280">收入拆分</text>')
    # legend
    lx = 320
    for i, lab in enumerate(labels):
        ly = 90 + i * 30
        body.append(f'<rect x="{lx}" y="{ly - 12}" width="14" height="14" rx="2" fill="{colors[i % len(colors)]}"/>')
        body.append(f'<text x="{lx + 20}" y="{ly}" font-size="12" fill="#1a1d21">{lab} {vals[i]*100:.0f}%</text>')
    return _svg_frame(480, 340, "".join(body))


def margin_trend_chart(gm, nm):
    """Line chart of gross/net margin over years."""
    years = sorted(gm.keys())
    W, H = 480, 300
    plot_x, plot_y, plot_w, plot_h = 50, 30, 400, 230
    vmin = min(min(gm.values()), min(nm.values())) - 2
    vmax = max(max(gm.values()), max(nm.values())) + 2
    def xmap(i):
        return plot_x + (i / (len(years) - 1)) * plot_w if len(years) > 1 else plot_x
    def ymap(v):
        return plot_y + (1 - (v - vmin) / (vmax - vmin)) * plot_h
    body = []
    # grid
    for v in [vmin, (vmin + vmax) / 2, vmax]:
        body.append(f'<line x1="{plot_x}" y1="{ymap(v)}" x2="{plot_x + plot_w}" y2="{ymap(v)}" stroke="#e5e7eb" stroke-width="1"/>')
        body.append(f'<text x="{plot_x - 6}" y="{ymap(v) + 4}" text-anchor="end" font-size="10" fill="#9ca3af">{v:.0f}%</text>')
    def polyline(series, color):
        pts = " ".join(f"{xmap(i):.1f},{ymap(v):.1f}" for i, (y, v) in enumerate(sorted(series.items())))
        return f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2"/>'
    body.append(polyline(gm, "#2563eb"))
    body.append(polyline(nm, "#16a34a"))
    # dots + x labels
    for i, y in enumerate(years):
        body.append(f'<circle cx="{xmap(i)}" cy="{ymap(gm[y])}" r="3" fill="#2563eb"/>')
        body.append(f'<circle cx="{xmap(i)}" cy="{ymap(nm[y])}" r="3" fill="#16a34a"/>')
        body.append(f'<text x="{xmap(i)}" y="{plot_y + plot_h + 18}" text-anchor="middle" font-size="11" fill="#6b7280">{y}</text>')
    # legend
    body.append(f'<rect x="{plot_x}" y="{H - 20}" width="12" height="12" fill="#2563eb"/><text x="{plot_x + 16}" y="{H - 10}" font-size="11" fill="#1a1d21">毛利率</text>')
    body.append(f'<rect x="{plot_x + 80}" y="{H - 20}" width="12" height="12" fill="#16a34a"/><text x="{plot_x + 96}" y="{H - 10}" font-size="11" fill="#1a1d21">净利率</text>')
    return _svg_frame(W, H, "".join(body))


def pe_band_chart(eps, years):
    """PE Band: price implied by P/E multiples 20x/24x/28x over EPS (synthetic)."""
    # synthetic: hold EPS flat, show bands as horizontal reference lines
    W, H = 480, 300
    plot_x, plot_y, plot_w, plot_h = 50, 30, 400, 230
    body = []
    bands = [("P/E 28x", eps * 28, "#dc2626"), ("P/E 24x", eps * 24, "#2563eb"), ("P/E 20x", eps * 20, "#16a34a")]
    vmax = eps * 30
    for label, val, color in bands:
        y = plot_y + (1 - val / vmax) * plot_h
        body.append(f'<line x1="{plot_x}" y1="{y}" x2="{plot_x + plot_w}" y2="{y}" stroke="{color}" stroke-width="1.5" stroke-dasharray="5 4"/>')
        body.append(f'<text x="{plot_x + plot_w + 6}" y="{y + 4}" font-size="10" fill="{color}">{label}</text>')
    # x axis = years
    for i, y in enumerate(years):
        body.append(f'<text x="{plot_x + i/(len(years)-1)*plot_w}" y="{plot_y + plot_h + 18}" text-anchor="middle" font-size="11" fill="#6b7280">{y}</text>')
    body.append(f'<text x="{plot_x + plot_w/2}" y="{H - 8}" text-anchor="middle" font-size="10" fill="#9ca3af">EPS 基准 {eps:.2f} CNY/股（合成）</text>')
    return _svg_frame(W, H, "".join(body))


def _cos(deg):
    import math
    return math.cos(math.radians(deg))


def _sin(deg):
    import math
    return math.sin(math.radians(deg))


def _build_charts(metrics, pack, football, wacc_x_g, valuation):
    biz = pack.get("business", {})
    years = sorted(pack["financials"].keys())
    f = pack["financials"][years[-1]]
    eps = fc._r2(f["net_income"] / pack["market"]["shares_outstanding"])
    return {
        "football_field": football_field_chart(football, pack["market"]["price"]),
        "wacc_heatmap": wacc_heatmap_chart(wacc_x_g),
        "revenue_mix": revenue_mix_chart(biz.get("segments", {})),
        "margin_trend": margin_trend_chart(metrics["gross_margin_series"], metrics["net_margin_series"]),
        "pe_band": pe_band_chart(eps, years),
    }
