"""Momentum Portfolio: a rules-based paper portfolio rebalanced on the first trading day of each month.

How it works (all rules are constants below):
1. Universe: liquid, rated, EQ-series stocks with a market cap of at least Rs 500 crore (from the saved daily scan).
2. Ranking (as of the last trading day of the PREVIOUS month, so there is no look-ahead): stocks must have a positive
   12-1 month return and trade above their 200-day average. Eligible stocks are ranked 1..N by a blend of percentile
   ranks: 35% volatility-adjusted 12-1 return, 25% 6-month return, 20% smoothness (frog-in-the-pan) and 20% closeness
   to the 52-week high. Ties are broken by RS Rating.
3. The top 40 form the candidate pool. The portfolio holds 20 stocks at equal weight (5% each, whole shares):
   - every holding that is still in the top 40 is KEPT,
   - every holding outside the top 40 is SOLD,
   - the freed slots are filled by the best-ranked pool stocks not yet held (maximum 5 per sector; a stock whose price is
     above one slot cannot be bought and is skipped).
4. Trades are filled at the first-trading-day close (the saved scan close). No brokerage, slippage or taxes are applied.
5. On every other day the job only marks the portfolio to market (daily value + benchmark level).

The job reads the saved scan (data/latest.csv) and downloads adjusted closes from Yahoo Finance only on a rebalance day.
State lives in data/momentum/momentum_portfolio.json. Nothing here changes the daily scan, ratings or other screens.
Paper portfolio for education: not investment advice.
"""
import json
import math
import os
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

import scan_guard

DATA_DIR = "data"
OUT_DIR = os.path.join(DATA_DIR, "momentum")
OUT_FILE = os.path.join(OUT_DIR, "momentum_portfolio.json")
IST = timezone(timedelta(hours=5, minutes=30))

START_CAPITAL = 500_000.0          # Rs 5 lakh paper capital (override: MOMENTUM_PORTFOLIO_CAPITAL)
PORTFOLIO_SIZE = 20                # holdings, equal weight = 5% each
CANDIDATE_POOL = 40                # top-ranked names that may be held
MAX_PER_SECTOR = 5                 # 0 switches the sector cap off
MIN_MARKET_CAP_CR = 500.0
REBALANCE_TOLERANCE = 0.01         # skip trims / top-ups smaller than 1% of portfolio value
MIN_SESSIONS = 253                 # 12 months of closes needed for the 12-1 return
LATE_AFTER_DAY = 5                 # a rebalance after this day of the month is flagged as late
KEEP_REBALANCES = 36               # monthly records kept in the file
MAX_NAV_ROWS = 2500                # daily value rows kept (about 10 years)
SCORE_WEIGHTS = {"risk_adj": 0.35, "ret_6m": 0.25, "smooth": 0.20, "near_high": 0.20}
EXCLUDED_SERIES = {"BE", "BZ", "BT", "ST", "SM", "RR", "IV"}   # trade-to-trade / SME / REIT / InvIT segments


class StalePriceError(RuntimeError):
    """A needed trade has no day-end price in today's scan; the rebalance is postponed to the next run."""


# ------------------------------------------------------------------ small helpers
def _money(value):
    return round(float(value), 2)


def _num(value, digits=2):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) or math.isinf(number) else round(number, digits)


def _text(value):
    return "" if value is None or (isinstance(value, float) and math.isnan(value)) else str(value)


def load_state(path=None):
    path = path or OUT_FILE
    try:
        with open(path, encoding="utf-8") as handle:
            loaded = json.load(handle)
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state, path=None):
    path = path or OUT_FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    temp_file = path + ".tmp"
    with open(temp_file, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=1, ensure_ascii=False)
        handle.write("\n")
    os.replace(temp_file, path)                         # a crash never leaves a half-written file


def price_map(frame):
    """{symbol: {price, company, sector}} from the saved daily scan."""
    prices = {}
    if frame is None or frame.empty or "Symbol" not in frame.columns:
        return prices
    for _, row in frame.iterrows():
        symbol = str(row.get("Symbol", "")).strip()
        price = pd.to_numeric(row.get("Close"), errors="coerce")
        if not symbol or pd.isna(price) or float(price) <= 0:
            continue
        prices[symbol] = {"price": float(price), "company": _text(row.get("Company Name")),
                          "sector": _text(row.get("Sector"))}
    return prices


# ------------------------------------------------------------------ 1. universe + ranking
def eligible_stocks(frame):
    """Rated, liquid, EQ-series stocks above the market-cap floor, with Yahoo tickers."""
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["Symbol", "Ticker", "Company Name", "Sector", "RS_Rating", "Close"])
    keep = pd.Series(True, index=frame.index)
    if "Liquid" in frame.columns:
        keep &= frame["Liquid"].fillna(False).astype(bool)
    if "Series" in frame.columns:
        keep &= ~frame["Series"].astype(str).str.upper().isin(EXCLUDED_SERIES)
    if "Market_Cap_Cr" in frame.columns:
        keep &= pd.to_numeric(frame["Market_Cap_Cr"], errors="coerce") >= MIN_MARKET_CAP_CR
    keep &= pd.to_numeric(frame["Close"], errors="coerce") > 0
    out = frame[keep].copy()
    out["Symbol"] = out["Symbol"].astype(str).str.strip()
    out["Ticker"] = out["Symbol"] + ".NS"
    out["Sector"] = out["Sector"].fillna("Unknown").astype(str) if "Sector" in out.columns else "Unknown"
    if "Company Name" not in out.columns:
        out["Company Name"] = ""
    if "RS_Rating" not in out.columns:
        out["RS_Rating"] = 0
    return out[["Symbol", "Ticker", "Company Name", "Sector", "RS_Rating", "Close"]].reset_index(drop=True)


def score_universe(close, universe, rank_date):
    """Rank eligible stocks using ONLY closes up to `rank_date`. Returns a frame sorted by rank (1 = best)."""
    columns = ["Rank", "Symbol", "Company Name", "Sector", "Momentum_Score", "Ret_12_1_%", "Ret_6M_%", "Vol_%",
               "Risk_Adj_12_1", "Smoothness", "Near_High_%", "RS_Rating", "Close"]
    rank_ts = pd.Timestamp(rank_date).normalize()
    history = close.loc[:rank_ts]
    records = []
    for _, stock in universe.iterrows():
        ticker = stock["Ticker"]
        if ticker not in history.columns:
            continue
        series = history[ticker].dropna()
        if len(series) < MIN_SESSIONS or (rank_ts - series.index[-1]).days > 7:
            continue
        last = float(series.iloc[-1])
        start, lagged = float(series.iloc[-MIN_SESSIONS]), float(series.iloc[-22])
        if not (start > 0 and lagged > 0 and last > 0):
            continue
        ret_12_1 = lagged / start - 1.0
        if ret_12_1 <= 0:                                           # absolute momentum: must be positive
            continue
        if last <= float(series.iloc[-200:].mean()):                # trend filter: above the 200-day average
            continue
        daily = series.pct_change().iloc[-252:]
        vol = float(daily.std() * math.sqrt(252))
        if not np.isfinite(vol) or vol <= 0:
            continue
        fip = 1.0 * ((daily < 0).mean() - (daily > 0).mean())       # sign is +1 because ret_12_1 > 0
        records.append({
            "Symbol": stock["Symbol"], "Company Name": stock["Company Name"], "Sector": stock["Sector"],
            "RS_Rating": stock["RS_Rating"], "Close": stock["Close"],
            "Ret_12_1_%": ret_12_1 * 100, "Ret_6M_%": (last / float(series.iloc[-127]) - 1.0) * 100,
            "Vol_%": vol * 100, "Risk_Adj_12_1": ret_12_1 / vol, "Smoothness": -fip * 100,
            "Near_High_%": (last / float(series.iloc[-252:].max()) - 1.0) * 100,
        })
    if not records:
        return pd.DataFrame(columns=columns)
    ranked = pd.DataFrame(records)
    pct = lambda column: ranked[column].rank(pct=True) * 100.0
    ranked["Momentum_Score"] = (SCORE_WEIGHTS["risk_adj"] * pct("Risk_Adj_12_1") + SCORE_WEIGHTS["ret_6m"] * pct("Ret_6M_%")
                                + SCORE_WEIGHTS["smooth"] * pct("Smoothness") + SCORE_WEIGHTS["near_high"] * pct("Near_High_%"))
    ranked = ranked.sort_values(["Momentum_Score", "RS_Rating", "Symbol"], ascending=[False, False, True]).reset_index(drop=True)
    ranked.insert(0, "Rank", np.arange(1, len(ranked) + 1))
    for column in ("Momentum_Score", "Ret_12_1_%", "Ret_6M_%", "Vol_%", "Risk_Adj_12_1", "Smoothness", "Near_High_%"):
        ranked[column] = ranked[column].round(2)
    return ranked[columns]


# ------------------------------------------------------------------ 2. who to hold
def choose_portfolio(ranked, held, price_of, nav, size=PORTFOLIO_SIZE, pool=CANDIDATE_POOL, max_per_sector=MAX_PER_SECTOR):
    """Pure selection rule. Returns kept / entries / exits / skipped without touching any state.

    kept    = holdings still in the top `pool`
    exits   = holdings outside the top `pool` (or no longer eligible)
    entries = best-ranked pool names not held, until `size` names (sector cap, one-slot price limit)
    """
    rows = ranked.head(pool).to_dict("records") if ranked is not None and len(ranked) else []
    rank_of = {r["Symbol"]: int(r["Rank"]) for r in ranked.to_dict("records")} if ranked is not None and len(ranked) else {}
    pool_symbols = {r["Symbol"] for r in rows}
    sector_of = {r["Symbol"]: r["Sector"] for r in (ranked.to_dict("records") if len(rank_of) else [])}
    held = list(held)
    kept = sorted([s for s in held if s in pool_symbols], key=lambda s: rank_of[s])[:size]
    exits = []
    for symbol in held:
        if symbol in kept:
            continue
        if symbol in pool_symbols:
            exits.append({"symbol": symbol, "reason": f"Above the {size}-stock limit"})
        elif symbol in rank_of:
            exits.append({"symbol": symbol, "reason": f"Fell out of top {pool} (rank {rank_of[symbol]})"})
        else:
            exits.append({"symbol": symbol, "reason": "No longer eligible (trend, liquidity or data)"})
    slot = nav / size if size else 0.0
    sector_count = {}
    for symbol in kept:
        sector_count[sector_of.get(symbol, "Unknown")] = sector_count.get(sector_of.get(symbol, "Unknown"), 0) + 1
    entries, skipped = [], []
    for row in rows:
        if len(kept) + len(entries) >= size:
            break
        symbol = row["Symbol"]
        if symbol in kept:
            continue
        sector = row["Sector"]
        price = price_of(symbol)
        if not price or price <= 0:
            skipped.append({"symbol": symbol, "rank": int(row["Rank"]), "reason": "No day-end price in the latest scan"})
        elif price > slot:
            skipped.append({"symbol": symbol, "rank": int(row["Rank"]), "reason": "Price above one equal-weight slot"})
        elif max_per_sector and sector_count.get(sector, 0) >= max_per_sector:
            skipped.append({"symbol": symbol, "rank": int(row["Rank"]), "reason": f"Sector cap ({max_per_sector}) reached: {sector}"})
        else:
            entries.append(symbol)
            sector_count[sector] = sector_count.get(sector, 0) + 1
    return {"kept": kept, "entries": entries, "exits": exits, "skipped": skipped, "slot": slot, "rank_of": rank_of}


# ------------------------------------------------------------------ 3. trades
def _held_price(holding, info):
    if info and info.get("price"):
        return float(info["price"])
    return float((holding or {}).get("last_price") or (holding or {}).get("avg_price") or 0)


def new_state(capital, trade_date):
    return {"version": 1, "name": "Momentum Portfolio", "start_capital": float(capital), "inception": str(trade_date)[:10],
            "cash": float(capital), "holdings": [], "trades": [], "snapshots": [], "nav_history": [], "rebalances": [],
            "last_rebalance": None, "last_rebalance_month": None,
            "settings": {"size": PORTFOLIO_SIZE, "pool": CANDIDATE_POOL, "max_per_sector": MAX_PER_SECTOR,
                         "min_market_cap_cr": MIN_MARKET_CAP_CR, "tolerance": REBALANCE_TOLERANCE,
                         "weights": SCORE_WEIGHTS, "costs": "none"}}


def should_rebalance(state, scan_date, force=False):
    """(do_it, why). A rebalance is due at the first saved scan of a month not yet rebalanced."""
    scan_date = str(scan_date)[:10]
    if not state or not state.get("last_rebalance_month"):
        return True, "first run: building the initial portfolio"
    last = str(state.get("last_rebalance") or "")[:10]
    if last and scan_date < last:
        return False, f"the saved scan ({scan_date}) is older than the last rebalance ({last})"
    if state["last_rebalance_month"] != scan_date[:7]:
        return True, "first trading day of a new month"
    if force:
        return True, "forced rebalance"
    return False, f"already rebalanced for {scan_date[:7]}"


def rank_date_for(close, trade_date, first_run):
    """Last trading day before the trade month began (the first run ranks on the latest day)."""
    trade_ts = pd.Timestamp(str(trade_date)[:10])
    if first_run:
        valid = close.index[close.index <= trade_ts]
    else:
        valid = close.index[close.index < trade_ts.replace(day=1)]
    if len(valid) == 0:
        raise RuntimeError("No price history before the rebalance date.")
    return valid[-1]


def rebalance(state, ranked, prices, trade_date, rank_date, scan_date="", bench=None, late=False, stale=None,
              scan_generated_at=""):
    """Apply the monthly rule to `state` (mutates and returns it). Equal weight, whole shares, no costs.

    `stale` = symbols whose scan close is a carried-forward price: they are never bought, and a rebalance that would have
    to SELL one raises StalePriceError (nothing is changed) so it is retried on the next run with a real day-end close.
    """
    stale = set(stale or ())
    trade_date = str(trade_date)[:10]
    holdings = {h["symbol"]: dict(h) for h in state.get("holdings", []) or []}
    cash = float(state.get("cash", 0) or 0)

    def price(symbol):
        return _held_price(holdings.get(symbol), prices.get(symbol))

    nav_before = cash + sum(float(h.get("units", 0)) * price(s) for s, h in holdings.items())
    size = int(state.get("settings", {}).get("size", PORTFOLIO_SIZE))
    plan = choose_portfolio(ranked, list(holdings), lambda s: None if s in stale else (prices.get(s) or {}).get("price"),
                            nav_before, size=size,
                            pool=int(state.get("settings", {}).get("pool", CANDIDATE_POOL)),
                            max_per_sector=int(state.get("settings", {}).get("max_per_sector", MAX_PER_SECTOR)))
    slot, rank_of = plan["slot"], plan["rank_of"]
    blocked = sorted(e["symbol"] for e in plan["exits"] if e["symbol"] in stale)
    if blocked:
        raise StalePriceError("no day-end price yet for " + ", ".join(blocked) + " (needs to be sold)")
    trades = []

    def record(symbol, action, units, px, reason):
        info = prices.get(symbol) or {}
        trades.append({"date": trade_date, "action": action, "symbol": symbol,
                       "company": info.get("company") or holdings.get(symbol, {}).get("company", ""),
                       "units": int(units), "price": _money(px), "value": _money(units * px), "reason": reason,
                       "cash_after": _money(cash), "rank": rank_of.get(symbol)})

    for item in plan["exits"]:                                       # 1) sell what left the pool
        symbol = item["symbol"]
        holding = holdings.pop(symbol)
        units, px = float(holding.get("units", 0)), price(symbol)
        cash += units * px
        record(symbol, "SELL", units, px, item["reason"])

    for symbol in plan["kept"]:                                      # 2) trim / top-up the keepers to equal weight
        if symbol in stale:
            continue                                                 # no day-end price today: leave the position as it is
        holding, px = holdings[symbol], price(symbol)
        held_units = int(holding.get("units", 0))
        delta = max(1, int(slot / px)) - held_units
        if abs(delta) * px < REBALANCE_TOLERANCE * nav_before:
            holding["last_price"], holding["last_price_date"] = _money(px), scan_date or trade_date
            continue
        if delta < 0:
            cash += -delta * px
            holding["units"] = held_units + delta
            record(symbol, "SELL", -delta, px, "Trim to equal weight")
        else:
            buy = min(delta, int(max(0.0, cash) / px))
            if buy > 0:
                cash -= buy * px
                total = held_units + buy
                holding["avg_price"] = (held_units * float(holding.get("avg_price", px)) + buy * px) / total
                holding["units"] = total
                record(symbol, "BUY", buy, px, "Top-up to equal weight")
        holding["cost"] = _money(holding["units"] * float(holding.get("avg_price", px)))
        holding["last_price"], holding["last_price_date"] = _money(px), scan_date or trade_date

    entered = []
    for symbol in plan["entries"]:                                   # 3) buy the best-ranked replacements
        px = price(symbol) if symbol in holdings else float(prices[symbol]["price"])
        units = min(int(slot / px), int(max(0.0, cash) / px))
        if units <= 0:
            plan["skipped"].append({"symbol": symbol, "rank": rank_of.get(symbol), "reason": "Not enough cash for one share"})
            continue
        cash -= units * px
        info = prices[symbol]
        holdings[symbol] = {"symbol": symbol, "company": info.get("company", ""), "sector": info.get("sector", ""),
                            "units": units, "avg_price": px, "cost": _money(units * px), "buy_date": trade_date,
                            "last_price": _money(px), "last_price_date": scan_date or trade_date}
        record(symbol, "BUY", units, px, f"New top-{plan_pool(state)} entry (rank {rank_of.get(symbol)})")
        entered.append(symbol)

    holdings_value = sum(float(h.get("units", 0)) * price(s) for s, h in holdings.items())
    nav_after = cash + holdings_value
    start = float(state.get("start_capital") or START_CAPITAL)
    month = trade_date[:7]
    pool_rows = []
    for row in ranked.head(plan_pool(state)).to_dict("records"):
        symbol = row["Symbol"]
        status = ("Kept" if symbol in plan["kept"] else "New entry" if symbol in entered else
                  "Skipped" if any(s["symbol"] == symbol for s in plan["skipped"]) else "Candidate")
        reason = next((s["reason"] for s in plan["skipped"] if s["symbol"] == symbol), "")
        pool_rows.append({"rank": int(row["Rank"]), "symbol": symbol, "company": row["Company Name"], "sector": row["Sector"],
                          "score": _num(row["Momentum_Score"]), "ret_12_1": _num(row["Ret_12_1_%"]),
                          "ret_6m": _num(row["Ret_6M_%"]), "vol": _num(row["Vol_%"]), "risk_adj": _num(row["Risk_Adj_12_1"]),
                          "smooth": _num(row["Smoothness"]), "near_high": _num(row["Near_High_%"]),
                          "close": _num(row["Close"]), "status": status, "note": reason})
    record_row = {"date": trade_date, "month": month, "rank_date": str(rank_date)[:10], "scan_date": str(scan_date or trade_date)[:10],
                  "late": bool(late), "scan_generated_at": str(scan_generated_at or ""), "eligible": int(len(ranked)), "nav_before": _money(nav_before), "nav_after": _money(nav_after),
                  "kept": list(plan["kept"]), "entered": entered, "exited": [dict(e) for e in plan["exits"]],
                  "skipped": plan["skipped"], "pool": pool_rows}
    state["cash"] = _money(cash)
    state["holdings"] = sorted(holdings.values(), key=lambda h: rank_of.get(h["symbol"], 9999))
    state["trades"] = (state.get("trades", []) or []) + trades
    state["rebalances"] = ([r for r in state.get("rebalances", []) or [] if r.get("month") != month] + [record_row])[-KEEP_REBALANCES:]
    state["snapshots"] = [s for s in state.get("snapshots", []) or [] if str(s.get("date", ""))[:10] != trade_date] + [{
        "date": trade_date, "month": month, "nav": _money(nav_after), "cash": _money(cash),
        "holdings_value": _money(holdings_value), "return_pct": round((nav_after / start - 1) * 100, 2) if start else 0.0,
        "names": len(holdings), "scan_date": str(scan_date or trade_date)[:10]}]
    state["last_rebalance"], state["last_rebalance_month"] = trade_date, month
    mark_to_market(state, prices, trade_date, bench, scan_date)
    return state


def plan_pool(state):
    return int(state.get("settings", {}).get("pool", CANDIDATE_POOL))


def mark_to_market(state, prices, date, bench=None, scan_date=""):
    """Refresh holding prices and add / replace today's value row."""
    date = str(date)[:10]
    value = 0.0
    for holding in state.get("holdings", []) or []:
        px = _held_price(holding, prices.get(holding["symbol"]))
        holding["last_price"], holding["last_price_date"] = _money(px), str(scan_date or date)[:10]
        value += float(holding.get("units", 0)) * px
    cash = float(state.get("cash", 0) or 0)
    nav = cash + value
    start = float(state.get("start_capital") or START_CAPITAL)
    row = {"date": date, "nav": _money(nav), "cash": _money(cash), "holdings_value": _money(value),
           "names": len(state.get("holdings", []) or []), "return_pct": round((nav / start - 1) * 100, 2) if start else 0.0,
           "bench": _num(bench, 2)}
    history = [r for r in state.get("nav_history", []) or [] if str(r.get("date", ""))[:10] != date] + [row]
    history.sort(key=lambda r: str(r.get("date", "")))
    state["nav_history"] = history[-MAX_NAV_ROWS:]
    return state


# ------------------------------------------------------------------ 4. views for the app
def summary(state):
    holdings = state.get("holdings", []) or []
    last = (state.get("nav_history") or [{}])[-1]
    start = float(state.get("start_capital") or START_CAPITAL)
    nav = float(last.get("nav") or state.get("cash") or start)
    hist = state.get("nav_history") or []
    bench_ret = None
    bench_rows = [r for r in hist if r.get("bench")]
    if len(bench_rows) >= 2 and bench_rows[0]["bench"]:
        bench_ret = round((bench_rows[-1]["bench"] / bench_rows[0]["bench"] - 1) * 100, 2)
    return {"nav": _money(nav), "start_capital": _money(start), "return_pct": round((nav / start - 1) * 100, 2),
            "cash": _money(last.get("cash", state.get("cash", 0))), "holdings_value": _money(last.get("holdings_value", 0)),
            "names": len(holdings), "invested_pct": round(float(last.get("holdings_value", 0)) / nav * 100, 2) if nav else 0.0,
            "bench_return_pct": bench_ret, "last_date": str(last.get("date", ""))[:10]}


def nav_frame(state):
    """Daily value and benchmark, both rebased to 100 at the first row that has a benchmark."""
    rows = state.get("nav_history", []) or []
    frame = pd.DataFrame([{"Date": pd.Timestamp(r["date"]), "Portfolio": r.get("nav"), "Benchmark": r.get("bench")} for r in rows])
    if frame.empty:
        return frame
    frame["Portfolio_Index"] = frame["Portfolio"] / float(frame["Portfolio"].iloc[0]) * 100
    first_bench = frame["Benchmark"].dropna()
    frame["Benchmark_Index"] = frame["Benchmark"] / float(first_bench.iloc[0]) * 100 if len(first_bench) else np.nan
    return frame


def pool_frame(record):
    rows = (record or {}).get("pool", []) or []
    frame = pd.DataFrame([{
        "Rank": r["rank"], "Symbol": r["symbol"], "Company Name": r["company"], "Sector": r["sector"],
        "Momentum_Score": r["score"], "Ret_12_1_%": r["ret_12_1"], "Ret_6M_%": r["ret_6m"], "Vol_%": r["vol"],
        "Risk_Adj_12_1": r["risk_adj"], "Smoothness": r["smooth"], "Near_High_%": r["near_high"], "Close": r["close"],
        "Status": r["status"] + (f" · {r['note']}" if r.get("note") else "")} for r in rows])
    return frame


def history_frame(state):
    rows = []
    for r in reversed(state.get("rebalances", []) or []):
        rows.append({"Date": r["date"], "Rank_Date": r["rank_date"], "Eligible": r["eligible"], "Kept": len(r["kept"]),
                     "Entered": len(r["entered"]), "Exited": len(r["exited"]),
                     "Entered_List": ", ".join(r["entered"]) or "–",
                     "Exited_List": ", ".join(f"{e['symbol']}" for e in r["exited"]) or "–", "NAV_After": r["nav_after"]})
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ 5. job entry point
def _benchmark_level(m, scan_date):
    try:
        series = m.get_benchmark()
        if series is None or len(series) == 0:
            return None
        series = series.dropna()
        series.index = pd.to_datetime(series.index).tz_localize(None).normalize()
        return float(series.asof(pd.Timestamp(scan_date)))
    except Exception as error:                      # the benchmark is only a comparison line
        print(f"Benchmark level unavailable ({error}); continuing without it.")
        return None


def main():
    import nse500_rs_rating as m

    frame, info = m.load_saved_results(DATA_DIR)
    scan_date = str(info.get("as_of", ""))[:10]
    if not scan_date:
        raise RuntimeError("The saved scan has no as_of date.")
    ok, why_not = scan_guard.scan_is_end_of_day(info)
    if not ok:                                       # trade and mark only from day-end closes, never live prices
        print(f"Momentum portfolio skipped: {why_not}. It will run on the next end-of-day scan.")
        return
    stale = scan_guard.stale_symbols(info)
    prices = price_map(frame)
    state = load_state()
    force = os.environ.get("MOMENTUM_REBALANCE_NOW", "").lower() in {"1", "true", "yes"}
    due, why = should_rebalance(state, scan_date, force)
    bench = _benchmark_level(m, scan_date)

    if not due:
        if state.get("holdings"):
            mark_to_market(state, prices, scan_date, bench, scan_date)
            save_state(state)
            summ = summary(state)
            print(f"Momentum portfolio {scan_date}: {why}. Value Rs {summ['nav']:,.0f} ({summ['return_pct']:+.2f}%), "
                  f"{summ['names']} holdings.")
        else:
            print(f"Momentum portfolio: nothing to do ({why}).")
        return

    import quant_momentum as qm

    universe = eligible_stocks(frame[~frame["Symbol"].astype(str).isin(stale)] if stale else frame)
    if universe.empty:
        raise RuntimeError("No eligible stocks in the saved scan.")
    print(f"Momentum portfolio rebalance for {scan_date}: {why}. Ranking {len(universe)} eligible stocks...")
    close = qm.download_adjusted_close(universe["Ticker"].tolist())
    first_run = not state or not state.get("last_rebalance_month")
    rank_date = rank_date_for(close, scan_date, first_run)
    ranked = score_universe(close, universe, rank_date)
    if len(ranked) < PORTFOLIO_SIZE:
        raise RuntimeError(f"Only {len(ranked)} stocks passed the momentum filters; refusing to rebalance.")
    if first_run:
        capital = float(os.environ.get("MOMENTUM_PORTFOLIO_CAPITAL", START_CAPITAL))
        state = new_state(capital, scan_date)
    late = (not first_run) and int(scan_date[8:10]) > LATE_AFTER_DAY
    try:
        state = rebalance(state, ranked, prices, scan_date, rank_date, scan_date, bench, late, stale,
                          str(info.get("generated_at", "")))
    except StalePriceError as error:
        print(f"Momentum portfolio rebalance postponed: {error}. The saved portfolio is unchanged; the next run retries.")
        return
    save_state(state)
    record = state["rebalances"][-1]
    summ = summary(state)
    print(f"Ranked {record['eligible']} stocks as of {record['rank_date']}. Kept {len(record['kept'])}, "
          f"entered {len(record['entered'])}, exited {len(record['exited'])}. Value Rs {summ['nav']:,.0f}, "
          f"cash Rs {summ['cash']:,.0f}.")
    if record["entered"]:
        print("Entered:", ", ".join(record["entered"]))
    for item in record["exited"]:
        print(f"Exited: {item['symbol']} ({item['reason']})")


if __name__ == "__main__":
    main()
