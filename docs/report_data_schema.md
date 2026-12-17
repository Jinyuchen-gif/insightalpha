# report_data.json Schema

The BB-style report is rendered from **structured data**, not free-form Markdown. This
file documents the canonical schema produced by `harness/deterministic/report_builder.py`
and consumed by `render_report.py` + `templates/bb_report.html.j2`.

## Top-level

```jsonc
{
  "meta": { ... },               // 首页信息条 + 评级/目标价
  "thesis": [ ... ],             // 结论先行 + 证据 + 引用 + 置信度
  "financial_summary": { ... },  // 财务摘要（A/E 标记、YoY、EPS、倍数）
  "valuation": { ... },          // football field、WACC×g、DCF 假设、同业
  "catalysts": [ ... ],          // 催化剂
  "risks": { ... },              // 上行 / 下行风险
  "citations": [ ... ],          // 数据来源引用
  "charts": { ... },             // 内联 SVG（football field、heatmap、mix、trend、pe band）
  "whatif_model": { ... },       // whatif_calc 导出的假设分支模型
  "rating_defs": [ ... ],        // 评级定义
  "disclaimer": "str",           // 免责声明
  "generated_at": "ISO8601"      // 生成时间
}
```

## meta

| Key | Type | Meaning |
|---|---|---|
| `ticker` | str | 股票代码（如 `600519`） |
| `company` | str | 公司名 |
| `sector` | str | 行业（如 `Baijiu — premium spirits`） |
| `rating` | str | `Overweight` / `Neutral` / `Underweight` |
| `target_price` | float | 目标价（CNY/股，= DCF 公允价值） |
| `current_price` | float | 现价（CNY/股） |
| `upside_pct` | float | 隐含上行空间（%） |
| `market_cap` | float | 市值（CNY mn） |
| `price_date` | str | 现价日期 |
| `w52_high` / `w52_low` | float | 52 周高低 |
| `currency` | str | `CNY` |

## thesis[]

每条论点遵循「结论先行 + 数据证据 + 引用 + 风险/反方 + 决策含义」：

```jsonc
{
  "conclusion": "str",   // 一句可证伪结论（含数字）
  "evidence": "str",     // 支撑指标 + 口径
  "citation": "C1",      // 引用 ID（对应 citations）
  "confidence": 0.90,    // 置信度 0–1
  "counter": "str"       // 可选：反方论点/敏感性风险
}
```

## financial_summary

```jsonc
{
  "currency": "CNY mn",
  "rows": [
    { "year": "2022", "tag": "A", "revenue": 127554, "revenue_yoy": null,
      "eps": 49.93, "gross_margin": 91.77, "net_margin": 49.17,
      "roe": 31.75, "fcf": 49700.0 }
    // tag: "A" = Actual（实际）, "E" = Estimate（预测）
  ],
  "pe": 22.3, "pb": 8.2, "ps": 11.0,
  "fcf_yield": 3.8, "revenue_cagr": 16.84,
  "roe_latest": 36.86, "fcf_latest": 73300.0
}
```

## valuation

```jsonc
{
  "football_field": [
    { "method": "DCF (两阶段)", "low": 988.1, "mid": 1162.52, "high": 1336.9 },
    { "method": "P/E (24x 目标)", "low": ..., "mid": ..., "high": ... }
  ],
  "wacc_x_g": {
    "label_rows": ["6.0%", "8.0%", "10.0%"],   // 阶段增速 g
    "label_cols": ["7.5%", "9.0%", "10.5%"],   // 折现率 WACC
    "matrix": [[1394.79, 1068.83, 865.28], ...], // 公允价值 CNY/股
    "base": 1162.52
  },
  "dcf_assumptions": { "fcf_latest": 73300.0, "growth_stage1": 8.0,
                       "years_stage1": 5, "growth_terminal": 2.5,
                       "discount": 9.0, "shares": 1256.2 },
  "peers": { "pe": {...}, "pb": {...} }
}
```

## charts

Inline SVG fragments (offline-renderable, PDF-printable), keyed by name:
`football_field`, `wacc_heatmap`, `revenue_mix`, `margin_trend`, `pe_band`.

## whatif_model

The full model dict from `harness/deterministic/whatif_calc.build_model_json(...)`:
`{ meta: {fingerprint, direction_threshold}, context, nodes, knobs, scenarios, reference }`.
The `reference` block is the Python-computed truth used by `whatif.html` for its
JS/Python consistency check (0-token, local).

## Determinism guarantees

- Every number traces to `finance_calc` / `whatif_calc` / `trust_calc` — no LLM arithmetic.
- The `whatif_model.meta.fingerprint` hashes the dependency graph; `whatif.html` asserts
  the same fingerprint on load and compares recomputed rows to `reference` within 0.02.
- The Markdown fallback (`report.md`) is derived from the same dict, so HTML/PDF/MD are
  consistent by construction.
