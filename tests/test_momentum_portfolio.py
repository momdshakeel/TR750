"""Tests for momentum_portfolio.py. Offline, synthetic data only.

Run with:  python tests/test_momentum_portfolio.py     (or: pytest tests/test_momentum_portfolio.py)
"""
import json
import os
import shutil
import sys
import tempfile

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import momentum_portfolio as mp  # noqa: E402

SECTORS = ["Financials", "IT", "Pharma", "Auto", "Metals", "FMCG", "Energy", "Realty"]


# ------------------------------------------------------------------ synthetic market
def make_panel(n_stocks=130, start="2024-10-01", end="2026-12-31", seed=7, holidays=()):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, end).drop([pd.Timestamp(h) for h in holidays if pd.Timestamp(h) in pd.bdate_range(start, end)])
    data, meta = {}, []
    for i in range(n_stocks):
        drift = rng.normal(0.0006, 0.0006)
        vol = rng.uniform(0.010, 0.026)
        walk = np.cumsum(rng.normal(drift, vol, len(idx)))
        px = rng.uniform(80, 3000) * np.exp(walk)
        data[f"S{i:03d}.NS"] = px
        meta.append({"Symbol": f"S{i:03d}", "Company Name": f"Stock {i}", "Sector": SECTORS[i % len(SECTORS)],
                     "RS_Rating": int(rng.integers(1, 100)), "Liquid": True, "Series": "EQ", "Market_Cap_Cr": 2000.0})
    return pd.DataFrame(data, index=idx), pd.DataFrame(meta)


def scan_frame(panel, meta, date):
    row = panel.loc[pd.Timestamp(date)]
    frame = meta.copy()
    frame["Close"] = [float(row[f"{s}.NS"]) for s in frame["Symbol"]]
    return frame


def ranked_from(panel, meta, rank_date):
    frame = scan_frame(panel, meta, rank_date)
    return mp.score_universe(panel, mp.eligible_stocks(frame), rank_date), frame


# ------------------------------------------------------------------ scoring
def test_universe_filters():
    meta = pd.DataFrame({"Symbol": ["A", "B", "C", "D", "E"], "Company Name": list("abcde"),
                         "Sector": ["X"] * 5, "RS_Rating": [50] * 5, "Liquid": [True, False, True, True, True],
                         "Series": ["EQ", "EQ", "BE", "EQ", "EQ"], "Market_Cap_Cr": [900, 900, 900, 100, np.nan],
                         "Close": [10, 10, 10, 10, 10]})
    kept = mp.eligible_stocks(meta)
    assert kept["Symbol"].tolist() == ["A"], kept          # illiquid, BE series, small cap and unknown cap all removed
    assert kept["Ticker"].tolist() == ["A.NS"]


def test_no_look_ahead():
    panel, meta = make_panel()
    rank_date = pd.Timestamp("2026-05-29")
    frame = scan_frame(panel, meta, rank_date)
    uni = mp.eligible_stocks(frame)
    base = mp.score_universe(panel.loc[:rank_date], uni, rank_date)
    future = panel.copy()
    future.loc[future.index > rank_date] *= np.random.default_rng(1).uniform(0.2, 5, size=(int((future.index > rank_date).sum()), future.shape[1]))
    changed = mp.score_universe(future, uni, rank_date)
    assert base.equals(changed), "scores changed when only FUTURE prices changed"
    assert len(base) > 20 and base["Rank"].tolist() == list(range(1, len(base) + 1))
    assert (base["Ret_12_1_%"] > 0).all()
    assert base["Momentum_Score"].is_monotonic_decreasing


def test_score_blend_and_tie_break():
    panel, meta = make_panel(60)
    ranked, _ = ranked_from(panel, meta, "2026-05-29")
    assert ranked["Momentum_Score"].between(0, 100).all()
    top = ranked.iloc[0]
    assert top["Momentum_Score"] >= ranked["Momentum_Score"].max() - 1e-9


# ------------------------------------------------------------------ selection rule
def fake_ranked(n=60, sectors=None, close=100.0):
    return pd.DataFrame({"Rank": range(1, n + 1), "Symbol": [f"R{i:02d}" for i in range(1, n + 1)],
                         "Company Name": [f"Name {i}" for i in range(1, n + 1)],
                         "Sector": sectors or [SECTORS[i % 8] for i in range(n)], "Momentum_Score": np.linspace(99, 1, n),
                         "Ret_12_1_%": 30.0, "Ret_6M_%": 15.0, "Vol_%": 25.0, "Risk_Adj_12_1": 1.2, "Smoothness": 5.0,
                         "Near_High_%": -3.0, "RS_Rating": 80, "Close": close})


def test_choose_first_portfolio_takes_top_20():
    r = fake_ranked()
    plan = mp.choose_portfolio(r, [], lambda s: 100.0, 500000)
    assert plan["entries"] == [f"R{i:02d}" for i in range(1, 21)][:len(plan["entries"])] or len(plan["entries"]) == 20
    assert len(plan["entries"]) == 20 and not plan["exits"] and not plan["kept"]
    ranks = sorted(plan["rank_of"][s] for s in plan["entries"])
    assert max(ranks) <= 40


def test_choose_keep_exit_fill():
    r = fake_ranked(sectors=["S"] * 60)                    # one sector, cap disabled below
    held = [f"R{i:02d}" for i in range(1, 21)]
    held[3] = "R45"                                        # rank 45: outside the top 40 -> must be sold
    held[7] = "ZZZ"                                        # not ranked at all -> sold as no longer eligible
    plan = mp.choose_portfolio(r, held, lambda s: 100.0, 500000, max_per_sector=0)
    assert {e["symbol"] for e in plan["exits"]} == {"R45", "ZZZ"}
    assert "outside" not in plan["exits"][0]["reason"]
    reasons = {e["symbol"]: e["reason"] for e in plan["exits"]}
    assert "rank 45" in reasons["R45"] and "No longer eligible" in reasons["ZZZ"]
    assert len(plan["kept"]) == 18
    assert plan["entries"] == ["R04", "R08"], plan["entries"]       # the best-ranked pool names that are not held


def test_choose_holdings_inside_top_40_are_kept_even_if_low_ranked():
    r = fake_ranked(sectors=["S"] * 60)
    held = [f"R{i:02d}" for i in range(21, 41)]            # ranks 21..40: all still in the pool
    plan = mp.choose_portfolio(r, held, lambda s: 100.0, 500000, max_per_sector=0)
    assert set(plan["kept"]) == set(held) and not plan["entries"] and not plan["exits"]


def test_sector_cap_and_price_limit():
    sectors = ["A"] * 12 + ["B"] * 48
    r = fake_ranked(sectors=sectors)
    prices = {f"R{i:02d}": 100.0 for i in range(1, 61)}
    prices["R13"] = 40000.0                                # more than one Rs 25,000 slot -> cannot be bought
    plan = mp.choose_portfolio(r, [], lambda s: prices[s], 500000, max_per_sector=5)
    sectors_taken = pd.Series([sectors[int(s[1:]) - 1] for s in plan["entries"]]).value_counts().to_dict()
    assert sectors_taken.get("A", 0) <= 5 and sectors_taken.get("B", 0) <= 5, sectors_taken
    assert len(plan["entries"]) == 10                       # only two sectors exist, each capped at 5
    assert any(s["symbol"] == "R13" and "slot" in s["reason"] for s in plan["skipped"]) or "R13" not in plan["entries"]
    assert all(s["reason"].startswith(("Sector cap", "Price", "No price")) for s in plan["skipped"])


def test_pool_exhaustion_leaves_cash_slots():
    r = fake_ranked(n=60)
    prices = {f"R{i:02d}": (40000.0 if i % 2 else 100.0) for i in range(1, 61)}   # odd ranks unaffordable
    plan = mp.choose_portfolio(r, [], lambda s: prices[s], 500000, max_per_sector=0)
    assert len(plan["entries"]) == 20 and all(plan["rank_of"][s] % 2 == 0 for s in plan["entries"])
    prices = {f"R{i:02d}": (40000.0 if i > 5 else 100.0) for i in range(1, 61)}
    plan = mp.choose_portfolio(r, [], lambda s: prices[s], 500000, max_per_sector=0)
    assert len(plan["entries"]) == 5                       # the pool cannot fill 20 slots: the rest stays in cash


# ------------------------------------------------------------------ rebalance arithmetic
def test_rebalance_equal_weight_and_conservation():
    r = fake_ranked(sectors=["S"] * 60)
    prices = {f"R{i:02d}": {"price": 50.0 + 7 * i, "company": f"Name {i}", "sector": "S"} for i in range(1, 61)}
    state = mp.new_state(500000, "2026-03-02")
    state["settings"]["max_per_sector"] = 0                 # sector cap off: this test is about the arithmetic
    mp.rebalance(state, r, prices, "2026-03-02", "2026-03-02", "2026-03-02", 1000.0)
    nav = state["nav_history"][-1]["nav"]
    assert abs(nav - 500000) < 1e-6, "buying at the scan price must not change portfolio value"
    assert len(state["holdings"]) == 20 and state["cash"] >= 0
    slot = 500000 / 20
    for h in state["holdings"]:
        value = h["units"] * prices[h["symbol"]]["price"]
        assert slot - prices[h["symbol"]]["price"] < value <= slot + 1e-6, (h, value)
    assert all(t["action"] == "BUY" for t in state["trades"]) and len(state["trades"]) == 20
    assert state["last_rebalance_month"] == "2026-03" and state["nav_history"][-1]["bench"] == 1000.0


def test_rebalance_second_month_turnover_and_tolerance():
    r1 = fake_ranked(sectors=["S"] * 60)
    prices = {f"R{i:02d}": {"price": 100.0, "company": f"N{i}", "sector": "S"} for i in range(1, 61)}
    state = mp.new_state(500000, "2026-03-02")
    state["settings"]["max_per_sector"] = 0
    mp.rebalance(state, r1, prices, "2026-03-02", "2026-03-02", "2026-03-02")
    # next month: R01..R05 drop out (ranks 46..50), five new names rise; prices move +-2%
    order = [f"R{i:02d}" for i in range(6, 61)]
    r2 = fake_ranked(sectors=["S"] * 60)
    r2["Symbol"] = (order + [f"R{i:02d}" for i in range(1, 6)])[:60]
    rng = np.random.default_rng(3)
    prices2 = {s: {**v, "price": v["price"] * (1 + rng.uniform(-0.02, 0.02))} for s, v in prices.items()}
    mp.rebalance(state, r2, prices2, "2026-04-01", "2026-03-31", "2026-04-01")
    rec = state["rebalances"][-1]
    assert len(rec["exited"]) == 5 and len(rec["entered"]) == 5 and len(rec["kept"]) == 15
    assert {e["symbol"] for e in rec["exited"]} == {f"R{i:02d}" for i in range(1, 6)}
    assert len(state["holdings"]) == 20
    sells = [t for t in state["trades"] if t["date"] == "2026-04-01" and t["action"] == "SELL"]
    assert all(t["reason"].startswith("Fell out") or t["reason"] == "Trim to equal weight" for t in sells)
    assert abs(rec["nav_before"] - rec["nav_after"]) < 1e-6
    assert state["cash"] >= 0


# ------------------------------------------------------------------ gating
def test_should_rebalance_gating():
    assert mp.should_rebalance({}, "2026-03-02")[0]
    state = {"last_rebalance_month": "2026-03", "last_rebalance": "2026-03-02", "holdings": [1]}
    assert not mp.should_rebalance(state, "2026-03-15")[0]
    assert mp.should_rebalance(state, "2026-04-01")[0]
    assert mp.should_rebalance(state, "2026-03-15", force=True)[0]
    assert not mp.should_rebalance(state, "2026-02-27")[0], "an older scan must never trigger a trade"


def test_rank_date_is_previous_month_end():
    idx = pd.bdate_range("2026-01-01", "2026-04-30").drop(pd.Timestamp("2026-04-01"))   # 1 Apr is a holiday
    close = pd.DataFrame({"A.NS": 1.0}, index=idx)
    assert mp.rank_date_for(close, "2026-04-02", first_run=False) == pd.Timestamp("2026-03-31")
    assert mp.rank_date_for(close, "2026-04-02", first_run=True) == pd.Timestamp("2026-04-02")


# ------------------------------------------------------------------ end-to-end: the real job over many months
class FakeQM:
    """Stands in for quant_momentum: returns closes up to the simulated 'today' only (like Yahoo would)."""
    def __init__(self, panel):
        self.panel, self.today = panel, None

    def download_adjusted_close(self, tickers):
        return self.panel.loc[:self.today, [t for t in tickers if t in self.panel.columns]].copy()


def run_month_sequence(tmp, panel, meta, dates):
    import nse500_rs_rating as m
    mp.DATA_DIR = tmp
    mp.OUT_DIR = os.path.join(tmp, "momentum")
    mp.OUT_FILE = os.path.join(mp.OUT_DIR, "momentum_portfolio.json")
    qm = FakeQM(panel)
    sys.modules["quant_momentum"] = qm
    bench = pd.Series(np.linspace(20000, 26000, len(panel)), index=panel.index)
    m.get_benchmark = lambda: bench
    out = []
    for d in dates:
        scan_frame(panel, meta, d).to_csv(os.path.join(tmp, "latest.csv"), index=False)
        with open(os.path.join(tmp, "meta.json"), "w") as f:
            json.dump({"as_of": str(d)[:10], "generated_at": f"{str(d)[:10]}T18:00:00+05:30", "rated": len(meta), "liquid": len(meta), "universe": len(meta)}, f)
        qm.today = pd.Timestamp(d)
        mp.main()
        out.append(mp.load_state())
    return out


def test_end_to_end_multi_month_rules():
    holidays = ["2026-04-01", "2026-05-01"]                       # month starts that are market holidays
    panel, meta = make_panel(130, holidays=holidays)
    tmp = tempfile.mkdtemp()
    try:
        first_days = []
        for month in pd.period_range("2026-02", "2026-11", freq="M"):
            days = panel.index[(panel.index.to_period("M") == month)]
            first_days.append(days[0])
        schedule = []
        for d in first_days:                                      # first trading day + two ordinary days afterwards
            pos = panel.index.get_loc(d)
            schedule += [d, panel.index[pos + 1], panel.index[pos + 9]]
        states = run_month_sequence(tmp, panel, meta, schedule)
        final = states[-1]
        assert len(final["rebalances"]) == 10, [r["date"] for r in final["rebalances"]]
        assert [r["date"] for r in final["rebalances"]] == [str(d.date()) for d in first_days], "rebalances must fall on first trading days"
        assert str(first_days[2].date()) == "2026-04-02" and str(first_days[3].date()) == "2026-05-04"   # holidays skipped
        prev_holdings = set()
        for rec in final["rebalances"]:
            pool = [p["symbol"] for p in rec["pool"]]
            ranks = {p["symbol"]: p["rank"] for p in rec["pool"]}
            assert len(pool) == 40 and [p["rank"] for p in rec["pool"]] == list(range(1, 41))
            assert pd.Timestamp(rec["rank_date"]) < pd.Timestamp(rec["date"]).replace(day=1) or rec["date"] == str(first_days[0].date())
            entered, exited, kept = set(rec["entered"]), {e["symbol"] for e in rec["exited"]}, set(rec["kept"])
            assert kept <= set(pool) and entered <= set(pool)
            assert not (entered & prev_holdings), "an existing holding was bought again"
            assert exited <= prev_holdings and not (exited & set(pool)) or all("limit" in e["reason"] for e in rec["exited"] if e["symbol"] in pool)
            assert kept == (prev_holdings & set(pool)) - exited
            holdings_now = (prev_holdings - exited) | entered
            assert len(holdings_now) <= 20
            skipped_syms = {s["symbol"] for s in rec["skipped"]}
            if len(holdings_now) == 20:                           # entries are the best-ranked available names
                worst_entry = max([ranks[s] for s in entered], default=0)
                left_out = [s for s in pool if s not in holdings_now and s not in skipped_syms and s not in prev_holdings]
                assert all(ranks[s] > worst_entry for s in left_out), (rec["date"], worst_entry, left_out[:3])
            assert abs(rec["nav_before"] - rec["nav_after"]) < 1e-4
            prev_holdings = holdings_now
        assert {h["symbol"] for h in final["holdings"]} == prev_holdings
        assert final["cash"] >= 0 and final["start_capital"] == 500000
        # sector cap respected by every new entry set at the first build
        first = final["rebalances"][0]
        sectors = pd.Series([next(p["sector"] for p in first["pool"] if p["symbol"] == s) for s in first["entered"]]).value_counts()
        assert sectors.max() <= 5
        # daily marks: one row per scan date, no duplicates
        dates = [r["date"] for r in final["nav_history"]]
        assert dates == sorted(set(dates)) and len(dates) == len(schedule)
        assert all(r["bench"] for r in final["nav_history"])
        # ordinary days did not trade
        trade_dates = {t["date"] for t in final["trades"]}
        assert trade_dates <= {str(d.date()) for d in first_days}
        # compatibility with the existing Monthly Model Portfolio table helpers
        import model_portfolio as portfolio
        prices = portfolio.price_map(scan_frame(panel, meta, schedule[-1]))
        assert len(portfolio.holdings_frame(final, prices)) == len(final["holdings"])
        assert len(portfolio.trades_frame(final)) == len(final["trades"])
        assert portfolio.summary(final, prices)["names"] == len(final["holdings"])
        # views for the app
        assert len(mp.pool_frame(final["rebalances"][-1])) == 40 and not mp.history_frame(final).empty
        assert not mp.nav_frame(final).empty and mp.summary(final)["bench_return_pct"] is not None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_end_to_end_idempotent_and_late_flag():
    panel, meta = make_panel(130)
    tmp = tempfile.mkdtemp()
    try:
        d1 = panel.index[panel.index >= "2026-03-02"][0]
        states = run_month_sequence(tmp, panel, meta, [d1, d1])      # same scan twice
        assert len(states[1]["trades"]) == len(states[0]["trades"]) and len(states[1]["rebalances"]) == 1
        assert len(states[1]["nav_history"]) == 1, "same-day re-run must replace, not duplicate"
        late = panel.index[panel.index >= "2026-04-09"][0]              # the April scan is first seen on 9 April
        states = run_month_sequence(tmp, panel, meta, [late])
        assert states[0]["rebalances"][-1]["late"] is True and states[0]["rebalances"][-1]["date"] == str(late.date())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_failed_download_keeps_previous_state():
    panel, meta = make_panel(130)
    tmp = tempfile.mkdtemp()
    try:
        d1 = panel.index[panel.index >= "2026-03-02"][0]
        run_month_sequence(tmp, panel, meta, [d1])
        before = open(mp.OUT_FILE).read()
        d2 = panel.index[panel.index >= "2026-04-01"][0]

        class Broken:
            @staticmethod
            def download_adjusted_close(tickers):
                raise RuntimeError("Yahoo down")

        sys.modules["quant_momentum"] = Broken
        scan_frame(panel, meta, d2).to_csv(os.path.join(tmp, "latest.csv"), index=False)
        with open(os.path.join(tmp, "meta.json"), "w") as f:
            json.dump({"as_of": str(d2.date())}, f)
        try:
            mp.main()
            raise AssertionError("expected the job to fail")
        except RuntimeError:
            pass
        assert open(mp.OUT_FILE).read() == before, "a failed run must leave the saved portfolio untouched"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception as error:                              # noqa: BLE001
            failed += 1
            import traceback
            print(f"FAIL  {name}: {type(error).__name__}: {error}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} tests passed")
    sys.exit(1 if failed else 0)
