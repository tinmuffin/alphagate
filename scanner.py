"""AlphaGate v3 Market-Wide Auto-Discovery Scanner
Runs every 30 minutes during US market hours via GitHub Actions ($0/month):
1. Scans 100+ major Nasdaq/S&P stocks (including TSLA, ORCL, NFLX, COIN, etc.)
   PLUS dynamically merges the current Top 25 trending tickers on Reddit (ApeWisdom).
2. Uses fast batch yf.download() to screen daily % dumps, 52W drawdowns, RSI-14, and 200D SMA.
3. Automatically promotes:
   - Your Core Watchlist & Roth holdings
   - Today's Top 12 Biggest Dumps across the market (e.g. -5% to -15% flushes)
   - Today's Top 12 Clean-Dip Setups
4. Enriches selected tickers with Yahoo + Google News RSS, Stocktwits, ApeWisdom Reddit buzz,
   Bull vs. Bear scenarios, and Short-Term vs. Long-Term Hold outlooks.
"""

from datetime import datetime, timezone
import json
import math
import os
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import pandas as pd
import requests
import yfinance as yf

# Always included in every scan
CORE_WATCHLIST = {
    "MSFT": ("Mega-Cap Tech", "Taxable Core"),
    "AMZN": ("Mega-Cap Tech", "Roth Core"),
    "GOOGL": ("Mega-Cap Tech", "Roth Core"),
    "META": ("Mega-Cap Tech", "Taxable Core"),
    "AAPL": ("Mega-Cap Tech", "Taxable Core"),
    "TSLA": ("EV & AI", "High-Beta Swing"),
    "AVGO": ("Semiconductors", "Roth Core"),
    "TSM": ("Semiconductors", "High-Beta Swing"),
    "NVDA": ("Semiconductors", "High-Beta Swing"),
    "AMD": ("Semiconductors", "High-Beta Swing"),
    "ANET": ("AI Infrastructure", "High-Beta Swing"),
    "VST": ("AI Power", "High-Beta Swing"),
    "CEG": ("AI Power", "High-Beta Swing"),
    "HOOD": ("Fintech", "Roth Satellite"),
    "SOFI": ("Fintech", "High-Beta Swing"),
    "PLTR": ("AI Software", "High-Beta Swing"),
    "CRWD": ("Cybersecurity", "Taxable Core"),
    "VOO": ("Broad Index", "Diversifier"),
    "QQQ": ("Broad Index", "Diversifier"),
    "SGOV": ("Cash Reserve", "Reserve"),
}

# Broad liquid US market pool (Nasdaq-100 + S&P leaders + popular growth)
MARKET_POOL = {
    "NFLX": ("Streaming", "Taxable Core"),
    "ORCL": ("Enterprise Cloud", "Taxable Core"),
    "CRM": ("Enterprise SaaS", "Taxable Core"),
    "ADBE": ("Software", "Taxable Core"),
    "NOW": ("Enterprise SaaS", "Taxable Core"),
    "INTU": ("Fintech Software", "Taxable Core"),
    "PANW": ("Cybersecurity", "Taxable Core"),
    "NET": ("Cloud Infrastructure", "High-Beta Swing"),
    "DDOG": ("Cloud Software", "High-Beta Swing"),
    "SNOW": ("Data Cloud", "High-Beta Swing"),
    "SHOP": ("E-Commerce", "High-Beta Swing"),
    "UBER": ("Mobility & Tech", "Taxable Core"),
    "ABNB": ("Consumer Tech", "High-Beta Swing"),
    "SPOT": ("Streaming", "High-Beta Swing"),
    "RBLX": ("Gaming", "High-Beta Swing"),
    "APP": ("AdTech & AI", "High-Beta Swing"),
    "MU": ("Semiconductors", "High-Beta Swing"),
    "QCOM": ("Semiconductors", "Taxable Core"),
    "ARM": ("Semiconductors", "High-Beta Swing"),
    "INTC": ("Semiconductors", "High-Beta Swing"),
    "TXN": ("Semiconductors", "Taxable Core"),
    "AMAT": ("Semiconductors", "Taxable Core"),
    "LRCX": ("Semiconductors", "Taxable Core"),
    "KLAC": ("Semiconductors", "Taxable Core"),
    "ASML": ("Semiconductors", "Taxable Core"),
    "MRVL": ("Semiconductors", "High-Beta Swing"),
    "SMCI": ("AI Servers", "High-Beta Swing"),
    "DELL": ("AI Servers", "High-Beta Swing"),
    "VRT": ("AI Power & Cooling", "High-Beta Swing"),
    "GEV": ("AI Power", "High-Beta Swing"),
    "COIN": ("Crypto & Fintech", "High-Beta Swing"),
    "MSTR": ("Crypto Proxy", "High-Beta Swing"),
    "PYPL": ("Fintech", "High-Beta Swing"),
    "XYZ": ("Fintech", "High-Beta Swing"),
    "AFRM": ("Fintech", "High-Beta Swing"),
    "JPM": ("Financials", "Diversifier"),
    "GS": ("Financials", "Diversifier"),
    "BAC": ("Financials", "Diversifier"),
    "V": ("Payments", "Diversifier"),
    "MA": ("Payments", "Diversifier"),
    "BRK-B": ("Diversified", "Diversifier"),
    "LLY": ("Healthcare", "Diversifier"),
    "UNH": ("Healthcare", "Diversifier"),
    "NVO": ("Healthcare", "Diversifier"),
    "ISRG": ("MedTech", "Diversifier"),
    "COST": ("Consumer Staples", "Diversifier"),
    "WMT": ("Consumer Staples", "Diversifier"),
    "HD": ("Retail", "Diversifier"),
    "TGT": ("Retail", "High-Beta Swing"),
    "NKE": ("Consumer", "High-Beta Swing"),
    "SBUX": ("Consumer", "High-Beta Swing"),
    "MCD": ("Consumer", "Diversifier"),
    "DIS": ("Media", "Diversifier"),
    "XOM": ("Energy", "Diversifier"),
    "CVX": ("Energy", "Diversifier"),
    "BA": ("Aerospace", "High-Beta Swing"),
    "LMT": ("Defense", "Diversifier"),
    "CAT": ("Industrials", "Diversifier"),
    "RKLB": ("Space Tech", "High-Beta Swing"),
    "ASTS": ("Space Tech", "High-Beta Swing"),
    "IONQ": ("Quantum", "High-Beta Swing"),
    "RIVN": ("EV", "High-Beta Swing"),
    "HIMS": ("Digital Health", "High-Beta Swing"),
    "BABA": ("China Tech", "High-Beta Swing"),
}

ROTH_HOLDINGS = {"AMZN", "GOOGL", "AVGO", "HOOD"}
IGNORE_REDDIT_TOKENS = {"USD", "USA", "CEO", "CFO", "IPO", "SEC", "FED", "GDP", "CPI", "FOMC", "ETF", "ATH", "ALL", "FOR", "THE", "BUY", "SELL", "HOLD", "CALL", "PUT", "AI", "EV", "DD"}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AlphaGateBot/3.0; +https://github.com/tinmuffin/alphagate)"
}

RED_FLAG_KEYWORDS = [
    "sec probe", "sec inquiry", "accounting", "doj", "subpoena", "missed deadline",
    "10-q", "delay", "internal controls", "fraud", "short seller", "short report",
    "ceo resigns", "step down", "restatement", "export violation", "criminal"
]

CAUTION_KEYWORDS = [
    "downgrade", "cut target", "order cut", "investigation", "antitrust",
    "lawsuit", "capex concern", "credit outlook", "tariff", "hearing", "merger talks end",
    "talks collapse", "called off"
]

BULL_WORDS = [
    "surge", "beat", "upgrade", "buy", "outperform", "record", "growth",
    "rebound", "rally", "strong", "raise", "bullish", "upside", "momentum", "deal"
]

BEAR_WORDS = [
    "plunge", "miss", "downgrade", "sell", "probe", "delay", "weak", "slump",
    "drop", "cut", "lawsuit", "warning", "bearish", "fall", "concern", "risk",
    "crash", "collapse", "end", "slides", "tumbles"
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


def score_headline_tone(text: str) -> str:
    low = text.lower()
    b_pos = sum(1 for w in BULL_WORDS if w in low)
    b_neg = sum(1 for w in BEAR_WORDS if w in low)
    if b_neg > b_pos:
        return "bearish"
    if b_pos > b_neg:
        return "bullish"
    return "neutral"


def fetch_google_news_rss(query: str, limit: int = 5) -> list[dict]:
    encoded = urllib.parse.quote_plus(query)
    url = f"https://news.google.com/rss/search?q={encoded}&hl=en-US&gl=US&ceid=US:en"
    items = []
    try:
        r = requests.get(url, headers=HEADERS, timeout=8)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.content)
        for item in root.findall(".//item")[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            source_el = item.find("source")
            source = (source_el.text or "News").strip() if source_el is not None else "News"
            if title:
                clean_title = title.rsplit(" - ", 1)[0] if " - " in title else title
                items.append({
                    "title": clean_title[:140],
                    "source": source[:28],
                    "tone": score_headline_tone(clean_title),
                    "url": link,
                })
    except Exception as exc:
        print(f"RSS error '{query}': {exc}")
    return items


def fetch_apewisdom_reddit() -> dict:
    reddit_map = {}
    for page in (1, 2):
        try:
            r = requests.get(
                f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}",
                headers=HEADERS,
                timeout=8,
            )
            if r.status_code != 200:
                continue
            for row in r.json().get("results", []):
                sym = str(row.get("ticker", "")).upper().strip()
                if not sym or sym in IGNORE_REDDIT_TOKENS or not re.match(r"^[A-Z]{1,5}$", sym):
                    continue
                mentions = int(row.get("mentions") or 0)
                prev_m = int(row.get("mentions_24h_ago") or 0)
                if prev_m > 0:
                    pct = int(round(((mentions - prev_m) / prev_m) * 100))
                    trend = f"{'+' if pct >= 0 else ''}{pct}% 24h"
                else:
                    trend = "New buzz"
                reddit_map[sym] = {
                    "rank": int(row.get("rank") or 999),
                    "mentions": mentions,
                    "upvotes": int(row.get("upvotes") or 0),
                    "trend": trend,
                }
        except Exception as exc:
            print(f"ApeWisdom page {page} error: {exc}")
    return reddit_map


def fetch_stocktwits_sentiment(symbol: str) -> tuple[int | None, str]:
    try:
        r = requests.get(
            f"https://api.stocktwits.com/api/2/streams/symbol/{symbol}.json",
            headers=HEADERS,
            timeout=5,
        )
        if r.status_code != 200:
            return None, ""
        bulls = bears = 0
        for m in r.json().get("messages", []):
            basic = ((m.get("entities") or {}).get("sentiment") or {}).get("basic")
            if basic == "Bullish":
                bulls += 1
            elif basic == "Bearish":
                bears += 1
        total = bulls + bears
        if total >= 3:
            pct = int(round((bulls / total) * 100))
            return pct, f"Stocktwits tape is {pct}% bullish ({bulls}B/{bears}S)."
    except Exception:
        pass
    return None, ""


def fetch_macro_pulse() -> dict:
    benchmarks = [
        ("^GSPC", "S&P 500", False),
        ("^IXIC", "Nasdaq", False),
        ("^VIX", "VIX", False),
        ("^TNX", "10Y Yield", True),
    ]
    indices = []
    spx_chg = 0.0
    vix_val = 18.0
    for yf_sym, label, is_yield in benchmarks:
        try:
            hist = yf.Ticker(yf_sym).history(period="5d")
            if not hist.empty:
                close = hist["Close"].dropna()
                cur = float(close.iloc[-1])
                prev = float(close.iloc[-2]) if len(close) >= 2 else cur
                chg = ((cur - prev) / prev) * 100 if prev else 0.0
                if yf_sym == "^GSPC":
                    spx_chg = chg
                if yf_sym == "^VIX":
                    vix_val = cur
                val_str = f"{cur:.2f}%" if is_yield else (f"{cur:.1f}" if yf_sym == "^VIX" else f"{cur:,.0f}")
                indices.append({"symbol": label, "value": val_str, "change_pct": round(chg, 2)})
        except Exception as exc:
            print(f"Macro fetch error {yf_sym}: {exc}")

    headlines = fetch_google_news_rss("stock market Federal Reserve FOMC Nasdaq tech stocks when:2d", limit=4)
    bear_h = sum(1 for h in headlines if h["tone"] == "bearish")
    bull_h = sum(1 for h in headlines if h["tone"] == "bullish")

    mood_score = 55
    if spx_chg <= -1.0:
        mood_score -= 20
    elif spx_chg >= 0.8:
        mood_score += 15
    if vix_val >= 22:
        mood_score -= 15
    elif vix_val <= 15:
        mood_score += 10
    mood_score += (bull_h - bear_h) * 5
    mood_score = max(15, min(90, mood_score))

    mood = "Risk-Off" if mood_score < 42 else ("Risk-On" if mood_score > 64 else "Cautious")
    regime = "pre_fomc" if any("fomc" in h["title"].lower() or "fed" in h["title"].lower() for h in headlines) else "standard"
    notes = [h["title"] for h in headlines[:3]] or [f"S&P 500 moved {spx_chg:+.2f}% with VIX near {vix_val:.1f}."]

    return {
        "regime": regime,
        "mood": mood,
        "mood_score": mood_score,
        "next_event": "FOMC / Macro Catalyst Watch" if regime == "pre_fomc" else "Normal Market Regime",
        "indices": indices,
        "notes": notes,
        "headlines": headlines[:3],
    }


def quick_score(symbol, drawdown_pct, rsi_14, vs_sma200_pct, pe=0, risk_status="clean", roth_overlap=False, category="High-Beta Swing"):
    if symbol == "SGOV":
        return 95
    score = 50.0
    dd = abs(drawdown_pct)
    if 15 <= dd <= 32:
        score += 22
    elif 10 <= dd < 15:
        score += 14
    elif 32 < dd <= 48:
        score += 12
    elif 5 <= dd < 10:
        score += 6

    if rsi_14 <= 30:
        score += 18
    elif rsi_14 <= 38:
        score += 12
    elif rsi_14 <= 45:
        score += 5
    elif rsi_14 >= 68:
        score -= 14

    if -6 <= vs_sma200_pct <= 2:
        score += 10
    elif vs_sma200_pct < -15:
        score -= 6

    if pe and 0 < pe <= 26:
        score += 10
    elif pe and 26 < pe <= 35:
        score += 4
    elif pe and pe > 60:
        score -= 8

    if not roth_overlap and category in ("Taxable Core", "Diversifier"):
        score += 6
    if roth_overlap:
        score -= 6
    if risk_status == "flagged":
        score -= 35
    elif risk_status == "caution":
        score -= 8

    return max(10, min(96, int(round(score))))


def collect_articles_and_risk(symbol: str, tk) -> tuple[list[dict], str, str, str]:
    articles = []
    seen = set()
    try:
        for item in (tk.news or [])[:5]:
            content = item.get("content", item) if isinstance(item, dict) else {}
            title = (content.get("title") or "").strip()
            provider = (content.get("provider") or {}).get("displayName", "Yahoo Finance")
            link = (content.get("canonicalUrl") or {}).get("url") or content.get("link") or f"https://finance.yahoo.com/quote/{symbol}"
            if title and title.lower() not in seen:
                seen.add(title.lower())
                articles.append({"title": title[:140], "source": str(provider)[:28], "tone": score_headline_tone(title), "url": link})
    except Exception:
        pass

    for art in fetch_google_news_rss(f"{symbol} stock news when:5d", limit=4):
        if art["title"].lower() not in seen:
            seen.add(art["title"].lower())
            articles.append(art)

    inf_note = f"Latest headline driver: {articles[0]['title']} ({articles[0]['source']})." if articles else "Price action driven primarily by broad market flows."

    joined = " | ".join(a["title"] for a in articles).lower()
    red_hits = [kw for kw in RED_FLAG_KEYWORDS if kw in joined]
    caution_hits = [kw for kw in CAUTION_KEYWORDS if kw in joined]

    if symbol in ("SGOV", "VOO", "QQQ"):
        return articles[:4], "clean", "Broad ETF / Treasury vehicle—no single-company governance risk.", inf_note
    if red_hits:
        return articles[:4], "flagged", f"HEADLINE FLAG ({', '.join(sorted(set(red_hits))[:3])}). Verify filings before buying.", inf_note
    if caution_hits:
        return articles[:4], "caution", f"Watch headlines ({', '.join(sorted(set(caution_hits))[:3])}). Prefer scaling in.", inf_note
    return articles[:4], "clean", "Clean news scan—no active SEC, accounting, or executive-exit flags detected.", inf_note


def get_earnings_days(tk):
    try:
        cal = tk.calendar
        if isinstance(cal, dict) and "Earnings Date" in cal and cal["Earnings Date"]:
            diff = (cal["Earnings Date"][0] - datetime.now(timezone.utc).date()).days
            if diff >= 0:
                return int(diff)
    except Exception:
        pass
    return None


def build_bull_bear_and_outlooks(symbol, price, change_pct, drawdown_pct, rsi_14, vs_sma200_pct, pe, fwd_pe, analyst_target, rev_growth, margin, risk_status, risk_note, roth_overlap, earnings_days):
    if symbol == "SGOV":
        return (
            ["Backed by 0–3M U.S. Treasuries with virtually zero drawdown.", "NY State & NYC local income tax exempt.", "Yield moves higher if the Fed hikes rates."],
            ["Zero equity upside during market rallies.", "Sell T+1 ahead of Jan 4 Roth deposit."],
            {
                "short_term": {"verdict": "Fill to $7,500 First", "horizon": "Next 30 Days", "summary": "Priority #1 until your full $7,500 Roth reserve is covered."},
                "long_term": {"verdict": "Cash Buffer Only", "horizon": "1–5 Years", "summary": "Park dry powder here; deploy excess into compounding equities."}
            }
        )

    upside = ((analyst_target - price) / price * 100) if analyst_target and price > 0 else 0
    bull = []
    if abs(drawdown_pct) >= 12:
        bull.append(f"Discounted {drawdown_pct:.1f}% off 52W high (RSI {rsi_14:.0f}), resetting entry risk/reward.")
    else:
        bull.append(f"Holding within {abs(drawdown_pct):.1f}% of 52-week highs with resilient relative strength.")
    if pe > 0:
        bull.append(f"Trades at ~{pe:.1f}x P/E" + (f" (~{fwd_pe:.1f}x forward)" if fwd_pe > 0 else "") + (f" with {margin:.0f}% profit margins." if margin > 0 else "."))
    if upside >= 10:
        bull.append(f"Wall Street consensus target (${analyst_target:.0f}) implies +{upside:.0f}% upside" + (f" with {rev_growth:+.0f}% revenue growth." if rev_growth else "."))
    elif not roth_overlap:
        bull.append("Zero overlap with your Roth IRA (AMZN/GOOGL/AVGO/HOOD)—clean taxable diversification.")
    else:
        bull.append("Core franchise already held inside your tax-free Roth IRA.")

    bear = []
    if risk_status != "clean":
        bear.append(risk_note)
    if change_pct <= -4.0:
        bear.append(f"Sharp {change_pct:.1f}% single-day flush signals heavy institutional selling—let dust settle before going all-in.")
    if earnings_days is not None and earnings_days <= 14:
        bear.append(f"Binary earnings release in ~{earnings_days} days raises gap risk.")
    if vs_sma200_pct < -8:
        bear.append(f"Trading {vs_sma200_pct:.1f}% below its 200-day moving average.")
    if pe > 45:
        bear.append(f"Elevated ~{pe:.1f}x P/E leaves valuation vulnerable to 5%+ yields and rate hikes.")
    if len(bear) < 2:
        bear.append("Elevated Treasury yields and FOMC rate-hike uncertainty weigh on equity multiples.")

    if risk_status == "flagged":
        st_v, st_s = "Avoid / Wait Clarity", "Active filing, governance, or regulatory red flag overrides cheap multiples. Wait for clear resolution."
    elif change_pct <= -6.0:
        st_v, st_s = "Let Flush Settle", f"Down {change_pct:.1f}% today—avoid catching a day-one waterfall; watch for a 2–3 day base or scale tiny."
    elif earnings_days is not None and earnings_days <= 10:
        st_v, st_s = "Wait Past Earnings", f"Earnings arrive in ~{earnings_days} days; skip sizing up ahead of a binary print."
    elif rsi_14 <= 34 and abs(drawdown_pct) >= 15:
        st_v, st_s = "Scale 50/50", f"Oversold pullback (RSI {rsi_14:.0f}, {drawdown_pct:.1f}% off high). Best scaled in two tranches around macro catalysts."
    elif rsi_14 >= 66:
        st_v, st_s = "Don't Chase", f"Extended short-term momentum (RSI {rsi_14:.0f}). Wait for a pullback toward support."
    else:
        st_v, st_s = "Hold / Watch", f"Neutral technical zone (RSI {rsi_14:.0f}, {vs_sma200_pct:+.1f}% vs 200D SMA)."

    if risk_status == "flagged":
        lt_v, lt_s = "Monitor Governance", "Strong core product, but accounting/regulatory overhangs must clear before committing multi-year capital."
    elif symbol in ("MSFT", "AMZN", "GOOGL", "VOO", "QQQ", "AAPL", "COST", "V", "MA"):
        lt_v, lt_s = "High-Conviction Core", "Fortress balance sheet and durable compounding justify holding through rate cycles."
    elif symbol in ("AVGO", "TSM", "META", "CRWD", "NFLX", "UBER", "LLY", "JPM", "ORCL"):
        lt_v, lt_s = "Core Compounder", "Category-leading scale with strong secular tailwinds; best accumulated on macro pullbacks."
    else:
        lt_v, lt_s = "High-Beta Satellite", "High upside paired with sharp drawdowns—keep position sizing disciplined alongside core holdings."

    return bull[:3], bear[:3], {
        "short_term": {"verdict": st_v, "horizon": "1–3 Months", "summary": st_s},
        "long_term": {"verdict": lt_v, "horizon": "1–5 Years", "summary": lt_s},
    }


def batch_screen(universe: dict, reddit_map: dict) -> list[dict]:
    symbols = list(universe.keys())
    print(f"Batch downloading 1Y history for {len(symbols)} tickers...")
    df = yf.download(symbols, period="1y", group_by="ticker", auto_adjust=True, threads=True, progress=False)

    screened = []
    for sym in symbols:
        try:
            sub = df[sym] if isinstance(df.columns, pd.MultiIndex) and sym in df.columns.get_level_values(0) else None
            if sub is None or sub.empty:
                continue
            close = sub["Close"].dropna()
            high = sub["High"].dropna()
            if len(close) < 20:
                continue
            price = float(close.iloc[-1])
            prev = float(close.iloc[-2]) if len(close) >= 2 else price
            chg = ((price - prev) / prev) * 100 if prev else 0.0
            high_52w = float(high.max())
            dd = ((price - high_52w) / high_52w) * 100 if high_52w else 0.0
            rsi = compute_rsi(close, 14)
            sma200 = float(close.rolling(min(200, len(close))).mean().iloc[-1])
            vs200 = ((price - sma200) / sma200) * 100 if sma200 else 0.0
            sector, category = universe[sym]
            qscore = quick_score(sym, dd, rsi, vs200, 0, "clean", sym in ROTH_HOLDINGS, category)
            screened.append({
                "symbol": sym,
                "sector": sector,
                "category": category,
                "price": round(price, 2),
                "change_pct": round(chg, 2),
                "high_52w": round(high_52w, 2),
                "drawdown_pct": round(dd, 1),
                "rsi_14": rsi,
                "vs_sma200_pct": round(vs200, 1),
                "quick_score": qscore,
                "is_core": sym in CORE_WATCHLIST,
                "reddit_rank": reddit_map.get(sym, {}).get("rank"),
            })
        except Exception:
            continue
    return screened


def send_alerts(top_clean_picks, big_dumps, macro_mood):
    lines = []
    if top_clean_picks:
        lines.append(f"AlphaGate Clean Dips 85+ ({macro_mood}):")
        for p in top_clean_picks[:4]:
            lines.append(f"• {p['symbol']} ({p['score']}/100) @ ${p['price']:.2f} ({p['change_pct']:+.1f}% today, {p['drawdown_pct']:.1f}% off high)")
    if big_dumps:
        lines.append("Biggest Market Dumps Today:")
        for d in big_dumps[:4]:
            lines.append(f"• {d['symbol']} {d['change_pct']:+.1f}% @ ${d['price']:.2f} (Score {d['score']})")
    if not lines:
        return
    message = "\n".join(lines)

    ntfy_topic = os.getenv("NTFY_TOPIC", "").strip()
    if ntfy_topic:
        try:
            requests.post(f"https://ntfy.sh/{ntfy_topic}", data=message.encode("utf-8"), headers={"Title": "AlphaGate v3 Radar", "Priority": "high"}, timeout=10)
        except Exception as exc:
            print(f"ntfy error: {exc}")

    discord_url = os.getenv("DISCORD_WEBHOOK", "").strip()
    if discord_url:
        try:
            requests.post(discord_url, json={"content": message}, timeout=10)
        except Exception as exc:
            print(f"Discord error: {exc}")


def main():
    print("Fetching macro pulse & Reddit trending...")
    macro = fetch_macro_pulse()
    reddit_map = fetch_apewisdom_reddit()

    # Build combined dynamic universe: Core + Broad Market Pool + Top 25 Reddit Trending
    universe = dict(CORE_WATCHLIST)
    for sym, meta in MARKET_POOL.items():
        if sym not in universe:
            universe[sym] = meta
    top_reddit_syms = sorted(reddit_map.items(), key=lambda kv: kv[1]["rank"])[:25]
    for sym, _ in top_reddit_syms:
        if sym not in universe:
            universe[sym] = ("Reddit Trending", "High-Beta Swing")

    screened = batch_screen(universe, reddit_map)
    if not screened:
        print("Batch screen returned 0 rows; preserving existing radar-data.json")
        sys.exit(0)

    # Pick: ALL Core + Top 10 Biggest Daily Dumps + Top 10 Highest Quick-Score Dips + Top 5 Reddit
    by_sym = {row["symbol"]: row for row in screened}
    selected_syms = set(s for s in CORE_WATCHLIST if s in by_sym)

    non_reserve = [r for r in screened if r["symbol"] != "SGOV"]
    for row in sorted(non_reserve, key=lambda r: r["change_pct"])[:12]:
        if row["change_pct"] <= -2.0:
            selected_syms.add(row["symbol"])
    for row in sorted(non_reserve, key=lambda r: r["quick_score"], reverse=True)[:12]:
        selected_syms.add(row["symbol"])
    for row in sorted([r for r in non_reserve if r["reddit_rank"]], key=lambda r: r["reddit_rank"])[:6]:
        selected_syms.add(row["symbol"])

    print(f"Enriching {len(selected_syms)} selected tickers (out of {len(screened)} screened)...")
    results = []
    for sym in sorted(selected_syms):
        base = by_sym[sym]
        try:
            tk = yf.Ticker(sym)
            info = {}
            try:
                info = tk.info or {}
            except Exception:
                info = {}

            name = (info.get("shortName") or info.get("longName") or sym)[:32]
            sector = info.get("sector") or base["sector"]
            pe_raw = info.get("trailingPE") or 0
            fwd_pe_raw = info.get("forwardPE") or 0
            pe = round(float(pe_raw), 1) if isinstance(pe_raw, (int, float)) and not math.isnan(pe_raw) and pe_raw > 0 else 0
            fwd_pe = round(float(fwd_pe_raw), 1) if isinstance(fwd_pe_raw, (int, float)) and not math.isnan(fwd_pe_raw) and fwd_pe_raw > 0 else 0
            target_raw = info.get("targetMeanPrice") or 0
            analyst_target = round(float(target_raw), 1) if isinstance(target_raw, (int, float)) and not math.isnan(target_raw) and target_raw > 0 else 0
            analyst_rating = str(info.get("recommendationKey") or "N/A").replace("_", " ").title()
            rev_g = round(float(info.get("revenueGrowth") or 0) * 100, 1) if info.get("revenueGrowth") else 0
            margin = round(float(info.get("profitMargins") or 0) * 100, 1) if info.get("profitMargins") else 0

            articles, risk_status, risk_note, inf_note = collect_articles_and_risk(sym, tk)
            earnings_days = None if sym in ("SGOV", "VOO", "QQQ") else get_earnings_days(tk)
            roth_overlap = sym in ROTH_HOLDINGS

            bull_n = sum(1 for a in articles if a["tone"] == "bullish")
            bear_n = sum(1 for a in articles if a["tone"] == "bearish")
            st_pct, st_note = (None, "") if sym in ("SGOV", "VOO", "QQQ") else fetch_stocktwits_sentiment(sym)
            red_info = reddit_map.get(sym)

            sent_score = 55 + (bull_n - bear_n) * 7
            if base["change_pct"] <= -5.0:
                sent_score -= 10
            if st_pct is not None:
                sent_score = int(round(sent_score * 0.6 + st_pct * 0.4))
            if risk_status == "flagged":
                sent_score = min(sent_score, 32)
            elif analyst_rating in ("Strong Buy", "Buy"):
                sent_score += 5
            sent_score = max(15, min(92, int(round(sent_score))))
            sent_label = "Safe Haven" if sym == "SGOV" else ("Bullish" if sent_score >= 65 else ("Bearish" if sent_score <= 42 else "Mixed"))

            social_parts = []
            if red_info:
                social_parts.append(f"Reddit #{red_info['rank']} ({red_info['mentions']} mentions, {red_info['trend']}).")
            else:
                social_parts.append("Low Reddit volume—not overcrowded.")
            if st_note:
                social_parts.append(st_note)

            score = quick_score(sym, base["drawdown_pct"], base["rsi_14"], base["vs_sma200_pct"], pe, risk_status, roth_overlap, base["category"])
            bull_case, bear_case, outlook = build_bull_bear_and_outlooks(
                sym, base["price"], base["change_pct"], base["drawdown_pct"], base["rsi_14"], base["vs_sma200_pct"],
                pe, fwd_pe, analyst_target, rev_g, margin, risk_status, risk_note, roth_overlap, earnings_days
            )

            thesis_parts = [f"{base['change_pct']:+.1f}% today" if abs(base["change_pct"]) >= 3.5 else f"{base['drawdown_pct']:.1f}% off high", f"RSI {base['rsi_14']:.0f}"]
            if pe > 0:
                thesis_parts.append(f"~{pe:.1f}x P/E")
            thesis_parts.append("flagged" if risk_status == "flagged" else ("zero Roth overlap" if not roth_overlap else "Roth core"))
            thesis = "Short-term Treasury ETF (~3.9% yield, NY/NYC tax-exempt) for your $7,500 Roth reserve." if sym == "SGOV" else (" · ".join(thesis_parts) + ".")

            t2_discount = 0.0 if sym == "SGOV" else (2.5 if base["category"] == "Diversifier" else (3.0 if base["category"] == "Taxable Core" else 4.5))

            results.append({
                "symbol": sym,
                "name": name,
                "sector": sector,
                "category": base["category"],
                "price": base["price"],
                "change_pct": base["change_pct"],
                "high_52w": base["high_52w"],
                "drawdown_pct": base["drawdown_pct"],
                "rsi_14": base["rsi_14"],
                "vs_sma200_pct": base["vs_sma200_pct"],
                "pe": pe,
                "fwd_pe": fwd_pe,
                "analyst_target": analyst_target,
                "analyst_rating": analyst_rating,
                "score": score,
                "risk_status": risk_status,
                "risk_note": risk_note,
                "roth_overlap": roth_overlap,
                "earnings_days": earnings_days,
                "t2_discount_pct": t2_discount,
                "is_big_dump": base["change_pct"] <= -3.5,
                "thesis": thesis,
                "sentiment": {
                    "score": sent_score,
                    "label": sent_label,
                    "reddit_rank": red_info["rank"] if red_info else None,
                    "reddit_mentions": red_info["mentions"] if red_info else 0,
                    "reddit_trend": red_info["trend"] if red_info else "Quiet",
                    "social_note": " ".join(social_parts),
                    "influencer_note": inf_note,
                },
                "bull_case": bull_case,
                "bear_case": bear_case,
                "outlook": outlook,
                "articles": articles,
            })
            print(f"Enriched {sym}: ${base['price']} ({base['change_pct']:+.1f}%) | Score {score}")
        except Exception as exc:
            print(f"Error enriching {sym}: {exc}")

    equities = sorted([r for r in results if r["symbol"] != "SGOV"], key=lambda x: x["score"], reverse=True)
    reserve = [r for r in results if r["symbol"] == "SGOV"]

    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scanned_universe_count": len(screened),
        "source": f"AlphaGate v3 Auto-Scan ({len(screened)} stocks screened)",
        "macro": macro,
        "tickers": equities + reserve,
    }

    with open("radar-data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    top_clean = [r for r in equities if r["score"] >= 85 and r["risk_status"] == "clean" and not r["roth_overlap"]]
    big_dumps = sorted([r for r in equities if r["change_pct"] <= -5.0], key=lambda x: x["change_pct"])
    send_alerts(top_clean, big_dumps, macro["mood"])


if __name__ == "__main__":
    main()
