"""AlphaGate Daily Market Scanner
Runs on GitHub Actions every weekday to refresh radar-data.json with live prices,
52-week pullbacks, 14-day RSI, 200-day SMA distance, P/E, earnings proximity,
and headline red-flag screening.
"""

from datetime import datetime, timezone
import json
import math
import os
import sys
import pandas as pd
import requests
import yfinance as yf

# Customize your universe here
WATCHLIST = [
    # Core Mega-Cap Tech
    ("MSFT", "Mega-Cap Tech", "Taxable Core"),
    ("AMZN", "Mega-Cap Tech", "Roth Core"),
    ("GOOGL", "Mega-Cap Tech", "Roth Core"),
    ("META", "Mega-Cap Tech", "Taxable Core"),
    ("AAPL", "Mega-Cap Tech", "Taxable Core"),
    # Semiconductors & AI Infrastructure
    ("AVGO", "Semiconductors", "Roth Core"),
    ("TSM", "Semiconductors", "High-Beta Swing"),
    ("NVDA", "Semiconductors", "High-Beta Swing"),
    ("AMD", "Semiconductors", "High-Beta Swing"),
    ("ANET", "AI Infrastructure", "High-Beta Swing"),
    # AI Power & Utilities
    ("VST", "AI Power", "High-Beta Swing"),
    ("CEG", "AI Power", "High-Beta Swing"),
    # Fintech & Growth
    ("HOOD", "Fintech", "Roth Satellite"),
    ("SOFI", "Fintech", "High-Beta Swing"),
    ("PLTR", "AI Software", "High-Beta Swing"),
    ("CRWD", "Cybersecurity", "Taxable Core"),
    # Benchmarks & Reserve
    ("VOO", "Broad Index", "Diversifier"),
    ("QQQ", "Broad Index", "Diversifier"),
    ("SGOV", "Cash Reserve", "Reserve"),
]

ROTH_HOLDINGS = {"AMZN", "GOOGL", "AVGO", "HOOD"}

RED_FLAG_KEYWORDS = [
    "sec probe", "sec inquiry", "accounting", "doj", "subpoena",
    "fraud", "short seller", "short report", "ceo resigns",
    "step down", "restatement", "export violation", "criminal"
]

CAUTION_KEYWORDS = [
    "downgrade", "cut target", "order cut", "investigation",
    "antitrust", "lawsuit", "capex concern", "credit outlook"
]


def compute_rsi(series: pd.Series, period: int = 14) -> float:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    rsi = 100 - (100 / (1 + rs))
    val = rsi.iloc[-1]
    return round(float(val), 1) if pd.notna(val) else 50.0


def scan_news_risk(ticker_obj) -> tuple[str, str]:
    try:
        news_items = ticker_obj.news or []
    except Exception:
        return "clean", "No active governance or regulatory flags detected in recent headlines."

    titles = []
    for item in news_items[:12]:
        content = item.get("content", item)
        title = content.get("title", "") if isinstance(content, dict) else ""
        if title:
            titles.append(title)

    joined = " | ".join(titles).lower()
    red_hits = [kw for kw in RED_FLAG_KEYWORDS if kw in joined]
    if red_hits:
        return "flagged", f"Headline flag detected ({', '.join(sorted(set(red_hits))[:3])}). Verify before buying."

    caution_hits = [kw for kw in CAUTION_KEYWORDS if kw in joined]
    if caution_hits:
        return "caution", f"Watch headlines ({', '.join(sorted(set(caution_hits))[:3])}). Prefer scaling in."

    return "clean", "No major governance, accounting, or regulatory flags in recent headlines."


def get_earnings_days(ticker_obj):
    try:
        cal = ticker_obj.calendar
        if isinstance(cal, dict) and "Earnings Date" in cal:
            dates = cal["Earnings Date"]
            if dates:
                next_dt = dates[0]
                today = datetime.now(timezone.utc).date()
                diff = (next_dt - today).days
                if diff >= 0:
                    return int(diff)
    except Exception:
        pass
    return None


def score_setup(symbol, drawdown_pct, rsi_14, vs_sma200_pct, pe, risk_status, roth_overlap, category):
    if symbol == "SGOV":
        return 95

    score = 50.0

    # 1. Pullback depth (sweet spot: -12% to -32% off 52w high)
    dd = abs(drawdown_pct)
    if 15 <= dd <= 32:
        score += 22
    elif 10 <= dd < 15:
        score += 14
    elif 32 < dd <= 45:
        score += 12
    elif 5 <= dd < 10:
        score += 6

    # 2. Oversold RSI
    if rsi_14 <= 30:
        score += 18
    elif rsi_14 <= 38:
        score += 12
    elif rsi_14 <= 45:
        score += 5
    elif rsi_14 >= 68:
        score -= 14

    # 3. 200-day SMA test
    if -6 <= vs_sma200_pct <= 2:
        score += 10
    elif vs_sma200_pct < -15:
        score -= 6

    # 4. Valuation floor
    if pe and 0 < pe <= 26:
        score += 10
    elif pe and 26 < pe <= 35:
        score += 4
    elif pe and pe > 55:
        score -= 8

    # 5. Portfolio fit & risk filters
    if not roth_overlap and category in ("Taxable Core", "Diversifier"):
        score += 6
    if roth_overlap:
        score -= 6

    if risk_status == "flagged":
        score -= 35
    elif risk_status == "caution":
        score -= 8

    return max(10, min(96, int(round(score))))


def build_thesis(symbol, drawdown_pct, rsi_14, vs_sma200_pct, pe, risk_status, roth_overlap):
    if symbol == "SGOV":
        return "Short-term Treasury ETF (~3.9% yield, NY/NYC tax-exempt). Default home for your $7,500 Roth reserve."
    parts = [f"{drawdown_pct:.1f}% off 52W high", f"RSI {rsi_14:.0f}"]
    if -5 <= vs_sma200_pct <= 2:
        parts.append("testing 200D SMA")
    if pe and pe > 0:
        parts.append(f"~{pe:.1f}x P/E")
    if risk_status == "flagged":
        parts.append("active risk flag—wait for clarity")
    elif not roth_overlap:
        parts.append("zero Roth overlap")
    else:
        parts.append("already held in Roth")
    return " · ".join(parts).capitalize() + "."


def send_alerts(top_clean_picks):
    if not top_clean_picks:
        return
    lines = ["AlphaGate Clean-Dip Alert (Score 85+):"]
    for p in top_clean_picks:
        lines.append(
            f"• {p['symbol']} ({p['score']}/100) @ ${p['price']:.2f} | "
            f"{p['drawdown_pct']:.1f}% off high | RSI {p['rsi_14']}"
        )
    message = "\n".join(lines)

    ntfy_topic = os.getenv("NTFY_TOPIC", "").strip()
    if ntfy_topic:
        try:
            requests.post(
                f"https://ntfy.sh/{ntfy_topic}",
                data=message.encode("utf-8"),
                headers={"Title": "AlphaGate Trade Radar", "Priority": "high"},
                timeout=10,
            )
            print("Sent ntfy alert.")
        except Exception as exc:
            print(f"ntfy alert failed: {exc}")

    discord_url = os.getenv("DISCORD_WEBHOOK", "").strip()
    if discord_url:
        try:
            requests.post(discord_url, json={"content": message}, timeout=10)
            print("Sent Discord alert.")
        except Exception as exc:
            print(f"Discord alert failed: {exc}")


def main():
    results = []
    for symbol, sector, category in WATCHLIST:
        try:
            tk = yf.Ticker(symbol)
            hist = tk.history(period="1y", auto_adjust=True)
            if hist.empty or len(hist) < 20:
                print(f"Skipping {symbol}: insufficient history")
                continue

            close = hist["Close"].dropna()
            price = float(close.iloc[-1])
            prev_close = float(close.iloc[-2]) if len(close) >= 2 else price
            change_pct = ((price - prev_close) / prev_close) * 100 if prev_close else 0.0
            high_52w = float(hist["High"].max())
            drawdown_pct = ((price - high_52w) / high_52w) * 100 if high_52w else 0.0
            rsi_14 = compute_rsi(close, 14)
            sma200 = float(close.rolling(min(200, len(close))).mean().iloc[-1])
            vs_sma200_pct = ((price - sma200) / sma200) * 100 if sma200 else 0.0

            info = {}
            try:
                info = tk.info or {}
            except Exception:
                info = {}

            name = info.get("shortName") or info.get("longName") or symbol
            pe_raw = info.get("trailingPE") or info.get("forwardPE") or 0
            pe = round(float(pe_raw), 1) if isinstance(pe_raw, (int, float)) and not math.isnan(pe_raw) and pe_raw > 0 else 0

            risk_status, risk_note = ("clean", "Short-term US Treasuries.") if symbol in ("SGOV", "VOO", "QQQ") else scan_news_risk(tk)
            earnings_days = None if symbol in ("SGOV", "VOO", "QQQ") else get_earnings_days(tk)
            roth_overlap = symbol in ROTH_HOLDINGS

            score = score_setup(symbol, drawdown_pct, rsi_14, vs_sma200_pct, pe, risk_status, roth_overlap, category)
            thesis = build_thesis(symbol, drawdown_pct, rsi_14, vs_sma200_pct, pe, risk_status, roth_overlap)
            t2_discount = 0.0 if symbol == "SGOV" else (2.5 if category == "Diversifier" else (3.0 if category == "Taxable Core" else 4.5))

            results.append({
                "symbol": symbol,
                "name": name[:32],
                "sector": sector,
                "price": round(price, 2),
                "change_pct": round(change_pct, 2),
                "high_52w": round(high_52w, 2),
                "drawdown_pct": round(drawdown_pct, 1),
                "rsi_14": rsi_14,
                "vs_sma200_pct": round(vs_sma200_pct, 1),
                "pe": pe,
                "score": score,
                "risk_status": risk_status,
                "risk_note": risk_note,
                "roth_overlap": roth_overlap,
                "category": category,
                "thesis": thesis,
                "earnings_days": earnings_days,
                "t2_discount_pct": t2_discount,
            })
            print(f"Scanned {symbol}: ${price:.2f} | Score {score}")
        except Exception as exc:
            print(f"Error scanning {symbol}: {exc}")

    if not results:
        print("No tickers scanned; keeping existing radar-data.json")
        sys.exit(0)

    # Sort equities by score descending (keep SGOV at end of feed so equities lead)
    equities = sorted([r for r in results if r["symbol"] != "SGOV"], key=lambda x: x["score"], reverse=True)
    reserve = [r for r in results if r["symbol"] == "SGOV"]
    ordered = equities + reserve

    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "GitHub Actions Live Scan (yfinance)",
        "macro": {
            "regime": "standard",
            "next_event": "Check FOMC / CPI calendar",
            "note": "Use 2-tranche scaling (50/50) around Fed decisions and earnings."
        },
        "tickers": ordered,
    }

    with open("radar-data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    top_clean = [
        r for r in equities
        if r["score"] >= 85 and r["risk_status"] == "clean" and not r["roth_overlap"]
    ]
    send_alerts(top_clean)


if __name__ == "__main__":
    main()
