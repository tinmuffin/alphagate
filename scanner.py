"""AlphaGate v2 Multi-Source Intelligence Scanner
Runs 3x every weekday via GitHub Actions ($0/month) to build radar-data.json:
- Live Macro Pulse (S&P 500, Nasdaq, VIX, 10Y Yield + top macro news RSS)
- Technicals & Fundamentals via yfinance (52W drawdown, RSI-14, 200D SMA, P/E, Analyst Targets)
- Reddit Buzz via ApeWisdom public API (r/wallstreetbets, r/stocks, r/investing mentions & 24h rank)
- News, Articles & Influencer Chatter via Google News RSS + Yahoo Finance news + Stocktwits fallback
- Automated Sentiment Score, Bull vs. Bear Scenarios, and Short-Term vs. Long-Term Hold Outlooks
"""

from datetime import datetime, timezone
import json
import math
import os
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import pandas as pd
import requests
import yfinance as yf

WATCHLIST = [
    ("MSFT", "Mega-Cap Tech", "Taxable Core"),
    ("AMZN", "Mega-Cap Tech", "Roth Core"),
    ("GOOGL", "Mega-Cap Tech", "Roth Core"),
    ("META", "Mega-Cap Tech", "Taxable Core"),
    ("AAPL", "Mega-Cap Tech", "Taxable Core"),
    ("AVGO", "Semiconductors", "Roth Core"),
    ("TSM", "Semiconductors", "High-Beta Swing"),
    ("NVDA", "Semiconductors", "High-Beta Swing"),
    ("AMD", "Semiconductors", "High-Beta Swing"),
    ("ANET", "AI Infrastructure", "High-Beta Swing"),
    ("VST", "AI Power", "High-Beta Swing"),
    ("CEG", "AI Power", "High-Beta Swing"),
    ("HOOD", "Fintech", "Roth Satellite"),
    ("SOFI", "Fintech", "High-Beta Swing"),
    ("PLTR", "AI Software", "High-Beta Swing"),
    ("CRWD", "Cybersecurity", "Taxable Core"),
    ("VOO", "Broad Index", "Diversifier"),
    ("QQQ", "Broad Index", "Diversifier"),
    ("SGOV", "Cash Reserve", "Reserve"),
]

ROTH_HOLDINGS = {"AMZN", "GOOGL", "AVGO", "HOOD"}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AlphaGateBot/2.0; +https://github.com/tinmuffin/alphagate)"
}

RED_FLAG_KEYWORDS = [
    "sec probe", "sec inquiry", "accounting", "doj", "subpoena", "missed deadline",
    "10-q", "delay", "internal controls", "fraud", "short seller", "short report",
    "ceo resigns", "step down", "restatement", "export violation", "criminal"
]

CAUTION_KEYWORDS = [
    "downgrade", "cut target", "order cut", "investigation", "antitrust",
    "lawsuit", "capex concern", "credit outlook", "tariff", "hearing"
]

BULL_WORDS = [
    "surge", "beat", "upgrade", "buy", "outperform", "record", "growth",
    "rebound", "rally", "strong", "raise", "bullish", "upside", "momentum", "deal"
]

BEAR_WORDS = [
    "plunge", "miss", "downgrade", "sell", "probe", "delay", "weak", "slump",
    "drop", "cut", "lawsuit", "warning", "bearish", "fall", "concern", "risk", "crash"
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


def fetch_google_news_rss(query: str, limit: int = 6) -> list[dict]:
    encoded = urllib.parse.quote_plus(query)
    url = f"https://news.google.com/rss/search?q={encoded}&hl=en-US&gl=US&ceid=US:en"
    items = []
    try:
        r = requests.get(url, headers=HEADERS, timeout=10)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.content)
        for item in root.findall(".//item")[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            source_el = item.find("source")
            source = (source_el.text or "News").strip() if source_el is not None else "News"
            if title:
                # Strip trailing " - Source" duplicate from Google News titles
                clean_title = title.rsplit(" - ", 1)[0] if " - " in title else title
                items.append({
                    "title": clean_title[:140],
                    "source": source[:30],
                    "tone": score_headline_tone(clean_title),
                    "url": link,
                })
    except Exception as exc:
        print(f"Google News RSS error for '{query}': {exc}")
    return items


def fetch_apewisdom_reddit() -> dict:
    """Fetches top 200 trending stocks on Reddit (WSB, r/stocks, r/investing)."""
    reddit_map = {}
    for page in (1, 2):
        try:
            r = requests.get(
                f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}",
                headers=HEADERS,
                timeout=10,
            )
            if r.status_code != 200:
                continue
            data = r.json()
            for row in data.get("results", []):
                sym = str(row.get("ticker", "")).upper()
                if not sym:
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
    """Optional live retail pulse from Stocktwits public symbol stream."""
    try:
        r = requests.get(
            f"https://api.stocktwits.com/api/2/streams/symbol/{symbol}.json",
            headers=HEADERS,
            timeout=6,
        )
        if r.status_code != 200:
            return None, ""
        msgs = r.json().get("messages", [])
        bulls = 0
        bears = 0
        for m in msgs:
            ent = (m.get("entities") or {}).get("sentiment") or {}
            basic = ent.get("basic")
            if basic == "Bullish":
                bulls += 1
            elif basic == "Bearish":
                bears += 1
        total = bulls + bears
        if total >= 3:
            pct = int(round((bulls / total) * 100))
            return pct, f"Stocktwits retail tape is {pct}% bullish ({bulls}B/{bears}S tagged)."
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

    notes = [h["title"] for h in headlines[:3]]
    if not notes:
        notes = [f"S&P 500 moved {spx_chg:+.2f}% with VIX near {vix_val:.1f}. Check macro calendar before sizing up."]

    return {
        "regime": regime,
        "mood": mood,
        "mood_score": mood_score,
        "next_event": "FOMC / Macro Catalyst Watch" if regime == "pre_fomc" else "Normal Market Regime",
        "indices": indices,
        "notes": notes,
        "headlines": headlines[:3],
    }


def collect_articles_and_risk(symbol: str, tk) -> tuple[list[dict], str, str, str]:
    articles = []
    seen = set()

    # 1. Yahoo Finance news
    try:
        for item in (tk.news or [])[:6]:
            content = item.get("content", item) if isinstance(item, dict) else {}
            title = (content.get("title") or "").strip()
            provider = (content.get("provider") or {}).get("displayName", "Yahoo Finance")
            link = (content.get("canonicalUrl") or {}).get("url") or content.get("link") or f"https://finance.yahoo.com/quote/{symbol}"
            if title and title.lower() not in seen:
                seen.add(title.lower())
                articles.append({
                    "title": title[:140],
                    "source": str(provider)[:28],
                    "tone": score_headline_tone(title),
                    "url": link,
                })
    except Exception:
        pass

    # 2. Google News RSS (broad articles + upgrades/downgrades)
    for art in fetch_google_news_rss(f"{symbol} stock news when:7d", limit=5):
        if art["title"].lower() not in seen:
            seen.add(art["title"].lower())
            articles.append(art)

    # 3. Influencer & Analyst chatter RSS
    inf_articles = fetch_google_news_rss(
        f'"{symbol}" stock (analyst OR upgrade OR downgrade OR Burry OR Reddit OR WallStreetBets) when:10d',
        limit=3,
    )
    inf_note = (
        f"Latest buzz: {inf_articles[0]['title']} ({inf_articles[0]['source']})."
        if inf_articles
        else "No major influencer/analyst flashpoints in the last 10 days—price action driven by macro flows."
    )

    joined = " | ".join(a["title"] for a in articles).lower()
    red_hits = [kw for kw in RED_FLAG_KEYWORDS if kw in joined]
    caution_hits = [kw for kw in CAUTION_KEYWORDS if kw in joined]

    if symbol in ("SGOV", "VOO", "QQQ"):
        return articles[:5], "clean", "Broad ETF / Treasury vehicle—no single-company governance risk.", inf_note
    if red_hits:
        return articles[:5], "flagged", f"HEADLINE FLAG ({', '.join(sorted(set(red_hits))[:3])}). Verify filings before buying.", inf_note
    if caution_hits:
        return articles[:5], "caution", f"Watch headlines ({', '.join(sorted(set(caution_hits))[:3])}). Prefer 2-tranche scaling.", inf_note
    return articles[:5], "clean", "Clean news scan—no active SEC, accounting, or executive-exit flags detected.", inf_note


def get_earnings_days(tk):
    try:
        cal = tk.calendar
        if isinstance(cal, dict) and "Earnings Date" in cal and cal["Earnings Date"]:
            next_dt = cal["Earnings Date"][0]
            diff = (next_dt - datetime.now(timezone.utc).date()).days
            if diff >= 0:
                return int(diff)
    except Exception:
        pass
    return None


def score_setup(symbol, drawdown_pct, rsi_14, vs_sma200_pct, pe, risk_status, roth_overlap, category):
    if symbol == "SGOV":
        return 95
    score = 50.0
    dd = abs(drawdown_pct)
    if 15 <= dd <= 32:
        score += 22
    elif 10 <= dd < 15:
        score += 14
    elif 32 < dd <= 45:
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
    elif pe and pe > 55:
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


def build_bull_bear_and_outlooks(
    symbol, price, drawdown_pct, rsi_14, vs_sma200_pct, pe, fwd_pe,
    analyst_target, rev_growth, margin, risk_status, risk_note,
    roth_overlap, earnings_days, sentiment_score
):
    if symbol == "SGOV":
        return (
            [
                "Backed by 0–3 month U.S. Treasuries with virtually zero drawdown.",
                "Exempt from NY State & NYC local income taxes.",
                "Yield adjusts upward automatically if the Fed hikes rates."
            ],
            [
                "No equity upside if markets stage a sharp rally.",
                "Remember to sell T+1 ahead of your Jan 4 Roth deposit."
            ],
            {
                "short_term": {"verdict": "Fill to $7,500 First", "horizon": "1–3 Months", "summary": "Priority #1 until your full $7,500 Roth reserve is covered."},
                "long_term": {"verdict": "Cash Buffer Only", "horizon": "1–5 Years", "summary": "Hold dry powder here; invest excess above reserve into compounding assets."}
            }
        )

    upside = ((analyst_target - price) / price * 100) if analyst_target and price > 0 else 0
    bull = []
    if abs(drawdown_pct) >= 12:
        bull.append(f"Discounted {drawdown_pct:.1f}% off its 52-week high with RSI at {rsi_14:.0f} (improved entry risk/reward).")
    else:
        bull.append(f"Relative strength holding within {abs(drawdown_pct):.1f}% of 52-week highs.")
    if pe > 0:
        bull.append(f"Valuation at ~{pe:.1f}x trailing P/E" + (f" (~{fwd_pe:.1f}x forward)" if fwd_pe > 0 else "") + (f" with {margin:.0f}% profit margins." if margin > 0 else "."))
    if upside >= 10:
        bull.append(f"Wall Street consensus target (${analyst_target:.0f}) implies +{upside:.0f}% upside" + (f" alongside {rev_growth:+.0f}% revenue growth." if rev_growth else "."))
    elif not roth_overlap:
        bull.append("Zero overlap with your Roth IRA (AMZN/GOOGL/AVGO/HOOD)—clean taxable diversification.")
    else:
        bull.append("Established core franchise already sheltered inside your tax-free Roth IRA.")

    bear = []
    if risk_status != "clean":
        bear.append(risk_note)
    if earnings_days is not None and earnings_days <= 14:
        bear.append(f"Binary earnings event in ~{earnings_days} days raises near-term gap risk.")
    if vs_sma200_pct < -8:
        bear.append(f"Trading {vs_sma200_pct:.1f}% below its 200-day moving average—downtrend momentum still heavy.")
    if pe > 38:
        bear.append(f"Elevated ~{pe:.1f}x P/E leaves the stock sensitive to 5%+ Treasury yields and Fed hikes.")
    if roth_overlap:
        bear.append("Already held in your Roth IRA—adding in taxable concentrates single-stock exposure.")
    if len(bear) < 2:
        bear.append("Macro rate-hike uncertainty and elevated yields can compress multiples near term.")

    # Short-Term Outlook (1-3 Months)
    if risk_status == "flagged":
        st_v, st_s = "Avoid / Wait Clarity", "Active governance, filing, or regulatory flag overrides cheap multiples. Wait for filings/headlines to clear."
    elif earnings_days is not None and earnings_days <= 10:
        st_v, st_s = "Wait Past Earnings", f"Earnings arrive in ~{earnings_days} days—avoid sizing up ahead of a binary gap."
    elif rsi_14 <= 34 and abs(drawdown_pct) >= 15:
        st_v, st_s = "Scale 50/50", f"Oversold setup (RSI {rsi_14:.0f}, {drawdown_pct:.1f}% off high). Best approached in two tranches around macro events."
    elif rsi_14 >= 66:
        st_v, st_s = "Don't Chase", f"Extended near-term momentum (RSI {rsi_14:.0f}). Wait for a pullback toward moving-average support."
    else:
        st_v, st_s = "Hold / Watch", f"Neutral technical zone (RSI {rsi_14:.0f}, {vs_sma200_pct:+.1f}% vs 200D SMA). Wait for stronger discount or catalyst."

    # Long-Term Outlook (1-5 Years)
    if risk_status == "flagged":
        lt_v, lt_s = "Monitor Governance", "Strong underlying business, but internal-control or regulatory issues must resolve cleanly before committing multi-year capital."
    elif symbol in ("MSFT", "AMZN", "GOOGL", "VOO", "QQQ"):
        lt_v, lt_s = "High-Conviction Core", "Durable moat, fortress balance sheet, and secular compounding justify holding through macro rate cycles."
    elif symbol in ("AVGO", "TSM", "META", "AAPL", "CRWD"):
        lt_v, lt_s = "Core Compounder", "Category-leading economics and multi-year secular tailwinds; best accumulated on macro-driven dips."
    else:
        lt_v, lt_s = "High-Beta Satellite", "Higher upside paired with wider drawdowns—keep position size disciplined alongside your core holdings."

    return bull[:3], bear[:3], {
        "short_term": {"verdict": st_v, "horizon": "1–3 Months", "summary": st_s},
        "long_term": {"verdict": lt_v, "horizon": "1–5 Years", "summary": lt_s},
    }


def send_alerts(top_clean_picks, macro_mood):
    if not top_clean_picks:
        return
    lines = [f"AlphaGate Radar ({macro_mood}) — Clean Dips 85+:"]
    for p in top_clean_picks:
        lines.append(
            f"• {p['symbol']} ({p['score']}/100) @ ${p['price']:.2f} | "
            f"{p['drawdown_pct']:.1f}% off high | RSI {p['rsi_14']} | Sent: {p['sentiment']['label']}"
        )
    message = "\n".join(lines)

    ntfy_topic = os.getenv("NTFY_TOPIC", "").strip()
    if ntfy_topic:
        try:
            requests.post(
                f"https://ntfy.sh/{ntfy_topic}",
                data=message.encode("utf-8"),
                headers={"Title": "AlphaGate v2 Radar", "Priority": "high"},
                timeout=10,
            )
        except Exception as exc:
            print(f"ntfy error: {exc}")

    discord_url = os.getenv("DISCORD_WEBHOOK", "").strip()
    if discord_url:
        try:
            requests.post(discord_url, json={"content": message}, timeout=10)
        except Exception as exc:
            print(f"Discord error: {exc}")


def main():
    print("Fetching macro pulse & Reddit ApeWisdom buzz...")
    macro = fetch_macro_pulse()
    reddit_map = fetch_apewisdom_reddit()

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

            name = (info.get("shortName") or info.get("longName") or symbol)[:32]
            pe_raw = info.get("trailingPE") or 0
            fwd_pe_raw = info.get("forwardPE") or 0
            pe = round(float(pe_raw), 1) if isinstance(pe_raw, (int, float)) and not math.isnan(pe_raw) and pe_raw > 0 else 0
            fwd_pe = round(float(fwd_pe_raw), 1) if isinstance(fwd_pe_raw, (int, float)) and not math.isnan(fwd_pe_raw) and fwd_pe_raw > 0 else 0
            target_raw = info.get("targetMeanPrice") or 0
            analyst_target = round(float(target_raw), 1) if isinstance(target_raw, (int, float)) and not math.isnan(target_raw) and target_raw > 0 else 0
            analyst_rating = str(info.get("recommendationKey") or "N/A").replace("_", " ").title()
            rev_g = round(float(info.get("revenueGrowth") or 0) * 100, 1) if info.get("revenueGrowth") else 0
            margin = round(float(info.get("profitMargins") or 0) * 100, 1) if info.get("profitMargins") else 0

            articles, risk_status, risk_note, inf_note = collect_articles_and_risk(symbol, tk)
            earnings_days = None if symbol in ("SGOV", "VOO", "QQQ") else get_earnings_days(tk)
            roth_overlap = symbol in ROTH_HOLDINGS

            # Sentiment synthesis (News tone + Stocktwits + Reddit + Analyst rating)
            bull_n = sum(1 for a in articles if a["tone"] == "bullish")
            bear_n = sum(1 for a in articles if a["tone"] == "bearish")
            st_pct, st_note = (None, "") if symbol in ("SGOV", "VOO", "QQQ") else fetch_stocktwits_sentiment(symbol)
            red_info = reddit_map.get(symbol)

            sent_score = 56 + (bull_n - bear_n) * 7
            if st_pct is not None:
                sent_score = int(round(sent_score * 0.6 + st_pct * 0.4))
            if risk_status == "flagged":
                sent_score = min(sent_score, 32)
            elif analyst_rating in ("Strong Buy", "Buy"):
                sent_score += 6
            sent_score = max(15, min(92, int(round(sent_score))))
            sent_label = "Safe Haven" if symbol == "SGOV" else ("Bullish" if sent_score >= 66 else ("Bearish" if sent_score <= 42 else "Mixed"))

            social_parts = []
            if red_info:
                social_parts.append(f"Reddit #{red_info['rank']} ({red_info['mentions']} mentions, {red_info['trend']}).")
            else:
                social_parts.append("Low Reddit chatter—not a crowded retail trade.")
            if st_note:
                social_parts.append(st_note)

            sentiment_obj = {
                "score": sent_score,
                "label": sent_label,
                "reddit_rank": red_info["rank"] if red_info else None,
                "reddit_mentions": red_info["mentions"] if red_info else 0,
                "reddit_trend": red_info["trend"] if red_info else "Quiet",
                "social_note": " ".join(social_parts),
                "influencer_note": inf_note,
            }

            score = score_setup(symbol, drawdown_pct, rsi_14, vs_sma200_pct, pe, risk_status, roth_overlap, category)
            bull_case, bear_case, outlook = build_bull_bear_and_outlooks(
                symbol, price, drawdown_pct, rsi_14, vs_sma200_pct, pe, fwd_pe,
                analyst_target, rev_g, margin, risk_status, risk_note,
                roth_overlap, earnings_days, sent_score
            )

            thesis_parts = [f"{drawdown_pct:.1f}% off 52W high", f"RSI {rsi_14:.0f}"]
            if pe > 0:
                thesis_parts.append(f"~{pe:.1f}x P/E")
            thesis_parts.append("active risk flag" if risk_status == "flagged" else ("zero Roth overlap" if not roth_overlap else "Roth core"))
            thesis = "Short-term Treasury ETF (~3.9% yield, NY/NYC tax-exempt) for your $7,500 Roth reserve." if symbol == "SGOV" else (" · ".join(thesis_parts) + ".")

            t2_discount = 0.0 if symbol == "SGOV" else (2.5 if category == "Diversifier" else (3.0 if category == "Taxable Core" else 4.5))

            results.append({
                "symbol": symbol,
                "name": name,
                "sector": sector,
                "category": category,
                "price": round(price, 2),
                "change_pct": round(change_pct, 2),
                "high_52w": round(high_52w, 2),
                "drawdown_pct": round(drawdown_pct, 1),
                "rsi_14": rsi_14,
                "vs_sma200_pct": round(vs_sma200_pct, 1),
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
                "thesis": thesis,
                "sentiment": sentiment_obj,
                "bull_case": bull_case,
                "bear_case": bear_case,
                "outlook": outlook,
                "articles": articles,
            })
            print(f"Scanned {symbol}: ${price:.2f} | Score {score} | Sent {sent_label}")
        except Exception as exc:
            print(f"Error scanning {symbol}: {exc}")

    if not results:
        print("No tickers scanned; preserving existing radar-data.json")
        sys.exit(0)

    equities = sorted([r for r in results if r["symbol"] != "SGOV"], key=lambda x: x["score"], reverse=True)
    reserve = [r for r in results if r["symbol"] == "SGOV"]

    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "AlphaGate v2 Auto-Scan (yfinance + ApeWisdom + Google News + Stocktwits)",
        "macro": macro,
        "tickers": equities + reserve,
    }

    with open("radar-data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    top_clean = [r for r in equities if r["score"] >= 85 and r["risk_status"] == "clean" and not r["roth_overlap"]]
    send_alerts(top_clean, macro["mood"])


if __name__ == "__main__":
    main()
