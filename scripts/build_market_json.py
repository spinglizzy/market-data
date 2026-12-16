"""Build market.json: sector/industry relative strength, trend and macro readings.

Runs in GitHub Actions after the US close. Output is read by the Thesis Board's
daily ideas scan and, later, the sector wall.
"""
import json
import math
import sys
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

BENCH = "SPY"

SECTORS = {
    "XLK": "Technology", "XLF": "Financials", "XLV": "Health Care", "XLE": "Energy",
    "XLI": "Industrials", "XLY": "Consumer Discretionary", "XLP": "Consumer Staples",
    "XLU": "Utilities", "XLB": "Materials", "XLRE": "Real Estate", "XLC": "Communication Services",
}

INDUSTRIES = {
    "SMH": "Semiconductors", "IGV": "Software", "CIBR": "Cybersecurity", "SKYY": "Cloud",
    "FINX": "Fintech", "ARKF": "Fintech (ARK)", "IAI": "Brokers & Exchanges",
    "KRE": "Regional Banks", "KBE": "Banks", "KIE": "Insurance",
    "ITB": "Homebuilders", "XHB": "Homebuilders & Suppliers", "PAVE": "Infrastructure",
    "XBI": "Biotech", "IHI": "Medical Devices", "PPH": "Pharma",
    "XOP": "Oil & Gas E&P", "OIH": "Oil Services", "URA": "Uranium", "TAN": "Solar",
    "GDX": "Gold Miners", "SIL": "Silver Miners", "XME": "Metals & Mining", "COPX": "Copper Miners",
    "ITA": "Aerospace & Defense", "IYT": "Transports", "JETS": "Airlines",
    "XRT": "Retail", "IBUY": "Online Retail", "BOTZ": "Robotics & AI",
}

BENCHMARKS = {"SPY": "S&P 500", "QQQ": "Nasdaq 100", "IWM": "Russell 2000", "RSP": "S&P 500 Equal Weight"}

MACRO = {
    "^TNX": "10Y Treasury yield (%)", "^IRX": "13W T-bill yield (%)", "CL=F": "WTI crude",
    "BZ=F": "Brent crude", "DX-Y.NYB": "US Dollar Index", "^VIX": "VIX", "GC=F": "Gold",
    "HG=F": "Copper", "TLT": "20Y+ Treasuries ETF", "BTC-USD": "Bitcoin",
}

RATIOS = {
    "ITB/SPY": ("ITB", "SPY", "Homebuilders vs market (homebuilder trigger)"),
    "FINX/SPY": ("FINX", "SPY", "Fintech vs market"),
    "XLF/SPY": ("XLF", "SPY", "Financials vs market"),
    "RSP/SPY": ("RSP", "SPY", "Breadth: equal weight vs cap weight"),
    "IWM/SPY": ("IWM", "SPY", "Small caps vs large caps"),
    "XLY/XLP": ("XLY", "XLP", "Risk appetite: discretionary vs staples"),
    "SMH/SPY": ("SMH", "SPY", "Semis vs market"),
}

# shortcut: NYSE full-day closures hardcoded through 2027, add the next year's before Jan 2028.
NYSE_HOLIDAYS = {date.fromisoformat(d) for d in (
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
    "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
)}

WINDOWS = {"1d": 1, "1w": 5, "1m": 21, "3m": 63, "6m": 126}


def r(x, nd=2):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), nd)


def last_completed_session(now=None):
    """Most recent NYSE session that has closed (16:00 New York time)."""
    if (now or datetime.now(timezone.utc)).year > max(NYSE_HOLIDAYS).year:
        print("WARNING: NYSE_HOLIDAYS needs the current year added", file=sys.stderr)
    ny = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    d = ny.date() if ny.hour >= 16 else ny.date() - timedelta(days=1)
    while d.weekday() >= 5 or d in NYSE_HOLIDAYS:
        d -= timedelta(days=1)
    return d


def published_as_of():
    """Session date of the market.json already in the repo, or None."""
    try:
        with open("market.json") as f:
            return date.fromisoformat(json.load(f)["as_of"])
    except (OSError, ValueError, KeyError):
        return None


def stale_is_ok(expected, published):
    """True while the published file is at most one session behind.

    Yahoo sometimes posts a session's closes hours late. One late day is normal and the
    next run picks it up, so it shouldn't fail the run (and email); two in a row should.
    """
    previous = last_completed_session(datetime(expected.year, expected.month, expected.day, 12, tzinfo=timezone.utc))
    return published is not None and published >= previous


def completed(s, expected):
    """Drop bars after `expected`: a late cron runs mid-session and Yahoo includes a live bar."""
    return s[s.index.date <= expected]


def download(tickers):
    for attempt in range(3):
        try:
            # threads=False: parallel downloads hit "database is locked" on yfinance's
            # sqlite cache and lost SPY entirely (run of 2026-11-12).
            df = yf.download(tickers, period="14mo", interval="1d", auto_adjust=True,
                             group_by="ticker", threads=False, progress=False)
            if not df.empty:
                return df
        except Exception as e:  # noqa: BLE001
            print(f"download attempt {attempt + 1} failed: {e}", file=sys.stderr)
        time.sleep(10 * (attempt + 1))
    raise SystemExit("Could not download price data")


def series(df, t):
    try:
        return df[t]["Close"].dropna()
    except KeyError:
        return None


def refetch(t):
    try:
        s = yf.Ticker(t).history(period="14mo", interval="1d", auto_adjust=True)["Close"].dropna()
    except Exception as e:  # noqa: BLE001
        print(f"{t}: history() failed: {e}", file=sys.stderr)
        return None
    s.index = s.index.tz_localize(None)  # match yf.download's naive date index
    return s


def fresh_closes(df, tickers, expected):
    """Per-ticker closes; tickers behind `expected` are re-fetched one at a time."""
    closes = {t: series(df, t) for t in tickers}
    closes = {t: completed(s, expected) if s is not None else None for t, s in closes.items()}
    behind = lambda t: closes[t] is None or closes[t].empty or closes[t].index[-1].date() < expected
    for attempt in range(3):
        stale = [t for t in tickers if behind(t)]
        if not stale:
            break
        print(f"attempt {attempt + 1}: {len(stale)} tickers missing {expected}: {stale}", file=sys.stderr)
        if attempt:
            time.sleep(30)
        for t in stale:
            s = refetch(t)
            if s is not None:
                s = completed(s, expected)
            if s is not None and not s.empty and (closes[t] is None or closes[t].empty
                                                  or s.index[-1] >= closes[t].index[-1]):
                closes[t] = s
    for t in tickers:
        if behind(t):
            last = closes[t].index[-1].date() if closes[t] is not None and not closes[t].empty else None
            print(f"MISSING {expected}: {t} (last {last})", file=sys.stderr)
    return closes


def closes_for(closes, t):
    s = closes.get(t)
    return s if s is not None and len(s) > 30 else None


def ret(s, n):
    if len(s) <= n:
        return None
    return (s.iloc[-1] / s.iloc[-1 - n] - 1) * 100


def metrics(s, bench):
    last = s.iloc[-1]
    out = {"close": r(last, 4 if last < 10 else 2), "date": s.index[-1].strftime("%Y-%m-%d")}
    for k, n in WINDOWS.items():
        out[f"ret_{k}"] = r(ret(s, n))
    if bench is not None:
        for k in ("1w", "1m", "3m"):
            a, b = ret(s, WINDOWS[k]), ret(bench, WINDOWS[k])
            out[f"rs_{k}"] = r(a - b) if a is not None and b is not None else None
    sma50 = s.rolling(50).mean().iloc[-1]
    sma200 = s.rolling(200).mean().iloc[-1] if len(s) >= 200 else float("nan")
    out["vs_sma50"] = r((last / sma50 - 1) * 100)
    out["vs_sma200"] = r((last / sma200 - 1) * 100)
    yr = s.iloc[-252:]
    out["from_52w_high"] = r((last / yr.max() - 1) * 100)
    out["from_52w_low"] = r((last / yr.min() - 1) * 100)
    # Basing tightness: 10-day closing range as % of price, vs its typical level over 3 months.
    rng = (s.rolling(10).max() - s.rolling(10).min()) / s * 100
    out["range_10d"] = r(rng.iloc[-1])
    out["range_10d_avg_3m"] = r(rng.iloc[-63:].mean())
    out["tight"] = bool(rng.iloc[-1] < 0.7 * rng.iloc[-63:].mean()) if not math.isnan(rng.iloc[-1]) else None
    return out


def score(m):
    vals = [m.get("rs_1w"), m.get("rs_1m"), m.get("rs_3m")]
    if any(v is None for v in vals):
        return None
    return 0.2 * vals[0] + 0.4 * vals[1] + 0.4 * vals[2]


def ratio_block(df, a, b):
    sa, sb = closes_for(df, a), closes_for(df, b)
    if sa is None or sb is None:
        return None
    s = (sa / sb).dropna()
    last = s.iloc[-1]
    sma50 = s.rolling(50).mean().iloc[-1]
    low_recent = s.iloc[-20:].min()
    low_prior = s.iloc[-40:-20].min()
    return {
        "value": r(last, 5),
        "chg_1w": r(ret(s, 5)), "chg_1m": r(ret(s, 21)), "chg_3m": r(ret(s, 63)),
        "vs_sma50": r((last / sma50 - 1) * 100),
        "higher_low_20d": bool(low_recent > low_prior),
        "history_60d": [r(v, 5) for v in s.iloc[-60:].tolist()],
    }


COMPACT_FIELDS = ["close", "ret_1d", "ret_1w", "ret_1m", "rs_1w", "rs_1m", "rs_3m", "rs_rank",
                  "vs_sma50", "vs_sma200", "from_52w_high", "tight"]
COMPACT_RATIO = ["value", "chg_1w", "chg_1m", "chg_3m", "vs_sma50", "higher_low_20d"]


def compact(data):
    """Small snapshot the Thesis Board stores in its database (doc meta/market)."""
    m, names, group = {}, {}, {}
    for g in ("benchmarks", "sectors", "industries", "macro"):
        for t, row in data[g].items():
            if "error" in row:
                continue
            names[t] = row["name"]
            group[t] = g
            m[t] = {k: row[k] for k in COMPACT_FIELDS if row.get(k) is not None}
    ratios = {k: {f: v[f] for f in COMPACT_RATIO if v.get(f) is not None} | {"desc": v.get("desc")}
              for k, v in data["ratios"].items() if "error" not in v}
    s = data["summary"]
    return {
        "as_of": data["as_of"], "generated_at": data["generated_at"],
        "sector_rank": s["sector_rank"], "industry_rank": s["industry_rank"],
        "leaders": s["industry_leaders_near_highs"], "basing": s["industries_basing"],
        "names": names, "group": group, "m": m, "ratios": ratios,
    }


def main():
    tickers = sorted(set(SECTORS) | set(INDUSTRIES) | set(BENCHMARKS) | set(MACRO)
                     | {x for a, b, _ in RATIOS.values() for x in (a, b)})
    expected = last_completed_session()
    df = fresh_closes(download(tickers), tickers, expected)
    bench = closes_for(df, BENCH)
    if bench is None:
        raise SystemExit("Benchmark SPY missing")
    if bench.index[-1].date() < expected:
        msg = f"Stale data: SPY last date {bench.index[-1].date()} < last session {expected}; not writing"
        if stale_is_ok(expected, published_as_of()):
            print(f"::warning::{msg}. Yahoo is late; the next run will retry.")
            return
        raise SystemExit(msg)

    def block(names, with_rs=True):
        out = {}
        for t, name in names.items():
            s = closes_for(df, t)
            if s is None:
                out[t] = {"name": name, "error": "no data"}
                continue
            m = metrics(s, bench if with_rs else None)
            m["name"] = name
            out[t] = m
        return out

    sectors = block(SECTORS)
    industries = block(INDUSTRIES)
    benchmarks = block(BENCHMARKS)
    macro = block(MACRO, with_rs=False)

    def ranked(group):
        rows = [(t, score(m)) for t, m in group.items() if "error" not in m]
        rows = [x for x in rows if x[1] is not None]
        rows.sort(key=lambda x: x[1], reverse=True)
        for i, (t, sc) in enumerate(rows, 1):
            group[t]["rs_score"] = r(sc)
            group[t]["rs_rank"] = i
        return [t for t, _ in rows]

    sector_rank = ranked(sectors)
    industry_rank = ranked(industries)

    leaders = [t for t in industry_rank[:10]
               if (industries[t].get("from_52w_high") or -99) > -10 and (industries[t].get("vs_sma50") or -1) > 0]
    basing = [t for t, m in industries.items()
              if m.get("tight") and (m.get("from_52w_high") or -99) > -12 and (m.get("vs_sma50") or -1) > -2]

    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "as_of": bench.index[-1].strftime("%Y-%m-%d"),
        "notes": {
            "returns": "ret_* are % price changes over 1d/1w(5d)/1m(21d)/3m(63d)/6m(126d).",
            "rs": "rs_* = ticker return minus SPY return over the window, in percentage points.",
            "rs_score": "0.2*rs_1w + 0.4*rs_1m + 0.4*rs_3m; rs_rank 1 = strongest in its group.",
            "trend": "vs_sma50/vs_sma200 and from_52w_high/low are % distances.",
            "tight": "True when the 10-day closing range is under 70% of its 3-month average (a basing sign).",
            "ratios": "higher_low_20d compares the lowest ratio of the last 20 sessions with the 20 before.",
            "macro": "^TNX and ^IRX are yields in percent; others are prices.",
        },
        "summary": {
            "sector_rank": sector_rank,
            "industry_rank": industry_rank,
            "industry_leaders_near_highs": leaders,
            "industries_basing": basing,
        },
        "benchmarks": benchmarks,
        "sectors": sectors,
        "industries": industries,
        "macro": macro,
        "ratios": {k: {"desc": d, **(ratio_block(df, a, b) or {"error": "no data"})} for k, (a, b, d) in RATIOS.items()},
    }
    with open("market.json", "w") as f:
        json.dump(data, f, indent=1)
    with open("market_compact.json", "w") as f:
        json.dump(compact(data), f, separators=(",", ":"))
    print(f"Wrote market.json as of {data['as_of']}: top sectors {sector_rank[:3]}, top industries {industry_rank[:5]}")


if __name__ == "__main__":
    main()
