"""Render the BB-style equity research report from report_data.json.

Pipeline: report_data.json -> (Jinja2) report.html -> (Edge headless) report.pdf
                                                      -> (Markdown) report.md

Usage:
    python -m render_report --data outputs/report_data.json [--out-dir outputs]
                            [--no-pdf] [--no-md]

The HTML is self-contained (CSS + inline SVG inlined), offline-viewable and
print-friendly (A4). PDF export uses the system Chromium/Edge headless mode
(``--print-to-pdf``) — no Playwright dependency required, but Playwright is used
if available for finer page-header/footer control.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


# --------------------------------------------------------------------------- #
# Markdown fallback (GitHub-readable degraded version)
# --------------------------------------------------------------------------- #

def render_markdown(data: dict) -> str:
    meta = data["meta"]
    fs = data["financial_summary"]
    val = data["valuation"]
    lines = []
    A = lines.append

    A(f"# {meta['company']} ({meta['ticker']}) — Equity Research")
    A("")
    A(f"> **InsightAlpha Research** · {meta['sector']} · {data['generated_at']}")
    A("")
    A("| 项目 | 值 |")
    A("|---|---|")
    A(f"| 评级 | **{meta['rating']}** |")
    A(f"| 目标价 | {meta['target_price']:.2f} CNY |")
    A(f"| 现价 | {meta['current_price']:.2f} CNY |")
    A(f"| 上行空间 | {meta['upside_pct']:+.1f}% |")
    A(f"| 市值 | {meta['market_cap']:,.0f} CNY mn |")
    A("")
    A("## Executive Summary")
    A("")
    for t in data["thesis"]:
        A(f"- **{t['conclusion']}**")
        A(f"  - 证据：{t['evidence']}（引用 [{t['citation']}]，置信度 {t['confidence']:.0%}）")
    A("")
    A("## Financial Summary (A=实际, E=预测)")
    A("")
    A("| 年度 | 营收(CNY mn) | YoY | EPS | 毛利率 | 净利率 | ROE | FCF(CNY mn) |")
    A("|---|---|---|---|---|---|---|---|")
    for r in fs["rows"]:
        yoy = f"{r['revenue_yoy']:.1f}%" if r["revenue_yoy"] is not None else "—"
        A(f"| {r['year']}{r['tag']} | {r['revenue']:,.0f} | {yoy} | {r['eps']:.2f} | "
          f"{r['gross_margin']:.1f}% | {r['net_margin']:.1f}% | {r['roe']:.1f}% | {r['fcf']:,.0f} |")
    A("")
    A("## Valuation")
    A("")
    A("| 方法 | 低 | 中 | 高 |")
    A("|---|---|---|---|")
    for m in val["football_field"]:
        A(f"| {m['method']} | {m['low']:.0f} | {m['mid']:.0f} | {m['high']:.0f} |")
    A("")
    A("### WACC × g 敏感性（公允价值 CNY/股）")
    A("")
    w = val["wacc_x_g"]
    A("| g \\ WACC | " + " | ".join(w["label_cols"]) + " |")
    A("|---|" + "---|" * len(w["label_cols"]))
    for i, r in enumerate(w["label_rows"]):
        A(f"| {r} | " + " | ".join(f"{v:,.0f}" for v in w["matrix"][i]) + " |")
    A("")
    A("## Catalysts")
    A("")
    for c in data["catalysts"]:
        A(f"- **{c['title']}**：{c['detail']}（{c['horizon']}）")
    A("")
    A("## Risks")
    A("")
    A("**上行：**")
    for r in data["risks"]["upside"]:
        A(f"- {r['title']}：{r['detail']}")
    A("")
    A("**下行：**")
    for r in data["risks"]["downside"]:
        A(f"- {r['title']}：{r['detail']}")
    A("")
    A("## What-If")
    A("")
    A(f"交互式假设分支见 `whatif.html`（模型指纹 `{data['whatif_model'].get('meta', {}).get('fingerprint', 'n/a')}`）。")
    A("")
    A("## Disclaimer")
    A("")
    A(f"> {data['disclaimer']} Not investment advice.")
    A("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# PDF export
# --------------------------------------------------------------------------- #

def _find_browser() -> str | None:
    """Return an executable path for a Chromium-based browser, if present."""
    candidates = [
        # Edge
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        # Chrome
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        # Chromium
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Chromium", "Application", "chrome.exe"),
    ]
    for p in candidates:
        if p and os.path.exists(p):
            return p
    return shutil.which("msedge") or shutil.which("chrome") or shutil.which("chromium")


def _pdf_via_playwright(html_path: str, pdf_path: str) -> bool:
    """Try Playwright (with header/footer) if installed; return True on success."""
    try:
        from playwright.sync_api import sync_playwright  # noqa: PLC0415
    except ImportError:
        return False
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto("file://" + html_path.replace("\\", "/"))
        page.pdf(
            path=pdf_path,
            format="A4",
            print_background=True,
            margin={"top": "16mm", "bottom": "16mm", "left": "14mm", "right": "14mm"},
            display_header_footer=True,
            header_template=(
                '<div style="font-size:8px;width:100%;text-align:center;color:#6b7280;">'
                'InsightAlpha Research · Equity Research</div>'),
            footer_template=(
                '<div style="font-size:8px;width:100%;text-align:center;color:#6b7280;">'
                '第 <span class="pageNumber"></span> 页 / 共 <span class="totalPages"></span> 页</div>'),
        )
        browser.close()
    return True


def _file_url(path: str) -> str:
    """Convert a Windows/Unix path to a proper file:// URL."""
    p = path.replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    return "file://" + p


def _pdf_via_headless_browser(html_path: str, pdf_path: str) -> bool:
    """Fallback: use system Edge/Chrome headless --print-to-pdf."""
    browser = _find_browser()
    if not browser:
        return False
    cmd = [browser, "--headless", "--disable-gpu", "--no-sandbox",
           "--print-to-pdf=" + pdf_path, "--no-pdf-header-footer",
           _file_url(html_path)]
    subprocess.run(cmd, check=False, capture_output=True, timeout=120)
    return os.path.exists(pdf_path) and os.path.getsize(pdf_path) > 0


def export_pdf(html_path: str, pdf_path: str) -> bool:
    if _pdf_via_playwright(html_path, pdf_path):
        return True
    return _pdf_via_headless_browser(html_path, pdf_path)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def render(data_path: str, out_dir: str, do_pdf: bool = True, do_md: bool = True) -> dict:
    with open(data_path, encoding="utf-8") as fh:
        data = json.load(fh)

    os.makedirs(out_dir, exist_ok=True)
    html_path = os.path.abspath(os.path.join(out_dir, "report.html"))
    pdf_path = os.path.abspath(os.path.join(out_dir, "report.pdf"))
    md_path = os.path.abspath(os.path.join(out_dir, "report.md"))

    # --- HTML (Jinja2 if available, else built-in minitemplate) ---
    css_path = os.path.join(HERE, "assets", "bb_report.css")
    with open(css_path, encoding="utf-8") as fh:
        css = fh.read()
    tpl_path = os.path.join(HERE, "templates", "bb_report.html.j2")
    with open(tpl_path, encoding="utf-8") as fh:
        tpl_text = fh.read()

    ctx = dict(data)
    ctx["css"] = css
    try:
        from jinja2 import Environment, FileSystemLoader  # noqa: PLC0415
        env = Environment(loader=FileSystemLoader(os.path.join(HERE, "templates")),
                          autoescape=False)
        template = env.get_template("bb_report.html.j2")
        html = template.render(**ctx)
    except ImportError:
        # Offline fallback: stdlib-only mini template engine (Jinja2 subset).
        sys.path.insert(0, HERE)
        from harness.minitemplate import render_template  # noqa: PLC0415
        html = render_template(tpl_text, ctx)
    with open(html_path, "w", encoding="utf-8") as fh:
        fh.write(html)

    # --- copy whatif.html + whatif_model.json next to report.html (for iframe) ---
    for fname in ("whatif.html", "whatif_model.json"):
        src = os.path.join(HERE, fname)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(out_dir, fname))

    # --- Markdown fallback ---
    if do_md:
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write(render_markdown(data))

    # --- PDF ---
    pdf_ok = False
    if do_pdf:
        pdf_ok = export_pdf(html_path, pdf_path)

    return {"html": html_path, "pdf": pdf_path if pdf_ok else None,
            "md": md_path, "pdf_ok": pdf_ok}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Render BB equity research report")
    ap.add_argument("--data", default=os.path.join(HERE, "outputs", "report_data.json"))
    ap.add_argument("--out-dir", default=os.path.join(HERE, "outputs"))
    ap.add_argument("--no-pdf", action="store_true", help="skip PDF export")
    ap.add_argument("--no-md", action="store_true", help="skip Markdown fallback")
    args = ap.parse_args(argv)

    result = render(args.data, args.out_dir, do_pdf=not args.no_pdf, do_md=not args.no_md)
    print(f"HTML : {result['html']}")
    print(f"PDF  : {result['pdf'] or '(skipped or unavailable)'}")
    print(f"MD   : {result['md']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
