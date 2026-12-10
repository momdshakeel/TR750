"""Tests: portfolios and shortlists must only use day-end closes. Offline, synthetic data only.

Run with:  python tests/test_scan_guard.py     (or: pytest tests/test_scan_guard.py)
"""
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import scan_guard as sg  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


def ist(text):
    return datetime.fromisoformat(text).replace(tzinfo=IST)


# ------------------------------------------------------------------ the time check
def test_intraday_scan_is_rejected_and_close_is_accepted():
    day = "2026-12-08"
    assert sg.scan_is_end_of_day({"as_of": day, "generated_at": f"{day}T14:10:00+05:30"})[0] is False
    assert sg.scan_is_end_of_day({"as_of": day, "generated_at": f"{day}T16:29:59+05:30"})[0] is False
    assert sg.scan_is_end_of_day({"as_of": day, "generated_at": f"{day}T16:30:00+05:30"})[0] is True
    assert sg.scan_is_end_of_day({"as_of": day, "generated_at": f"{day}T18:08:58+05:30"})[0] is True
    assert sg.scan_is_end_of_day({"as_of": day, "generated_at": "2026-12-09T09:00:00+05:30"})[0] is True   # written next morning
    ok, why = sg.scan_is_end_of_day({"as_of": day, "generated_at": f"{day}T11:00:00+05:30"})
    assert not ok and "11:00 IST" in why and "live" in why


def test_time_zones_and_missing_stamps():
    assert sg.scan_is_end_of_day({"as_of": "2026-12-08", "generated_at": "2026-12-08T11:30:00+00:00"})[0] is True    # 17:00 IST
    assert sg.scan_is_end_of_day({"as_of": "2026-12-08", "generated_at": "2026-12-08T08:00:00+00:00"})[0] is False   # 13:30 IST
    assert sg.scan_is_end_of_day({"as_of": "2026-12-08", "generated_at": "2026-12-08T14:00:00"})[0] is False         # naive = IST
    assert sg.scan_is_end_of_day({})[0] is True and sg.scan_is_end_of_day({"as_of": "2026-12-08"})[0] is True
    assert sg.scan_is_end_of_day({"as_of": "2026-12-08", "generated_at": "garbage"})[0] is True


def test_override_switch():
    os.environ["ALLOW_INTRADAY_SCAN"] = "1"
    try:
        assert sg.scan_is_end_of_day({"as_of": "2026-12-08", "generated_at": "2026-12-08T10:00:00+05:30"})[0] is True
    finally:
        del os.environ["ALLOW_INTRADAY_SCAN"]


# ------------------------------------------------------------------ the unfinished bar
def market_data(last="2026-12-08", tz=None):
    idx = pd.bdate_range(end=last, periods=6)
    if tz:
        idx = idx.tz_localize(tz)
    frames = {k: pd.DataFrame({"A.NS": np.arange(6, dtype=float), "B.NS": np.arange(6, dtype=float) + 10}, index=idx)
              for k in ("Close", "High", "Low", "Volume")}
    return frames


def test_live_bar_dropped_only_while_market_is_open():
    md = market_data()
    cleaned, dropped = sg.drop_unfinished_session(md, now=ist("2026-12-08T14:00:00"))
    assert str(dropped) == "2026-12-08"
    assert all(str(f.index[-1].date()) == "2026-12-07" and len(f) == 5 for f in cleaned.values())
    assert len(md["Close"]) == 6, "the input must not be modified"
    for now in ("2026-12-08T16:30:00", "2026-12-08T17:05:00", "2026-12-09T08:00:00", "2026-12-06T12:00:00"):
        same, dropped = sg.drop_unfinished_session(market_data(), now=ist(now))
        assert dropped is None and len(same["Close"]) == 6, now
    tz_md = market_data(tz="Asia/Kolkata")
    cleaned, dropped = sg.drop_unfinished_session(tz_md, now=ist("2026-12-08T10:00:00"))
    assert dropped is not None and len(cleaned["Close"]) == 5


def test_stale_last_bar_detection():
    md = market_data()
    md["Volume"].iloc[-1, md["Volume"].columns.get_loc("B.NS")] = np.nan      # B has no real bar on the last day
    md["Close"].iloc[-1, md["Close"].columns.get_loc("B.NS")] = md["Close"]["B.NS"].iloc[-2]   # carried forward
    assert sg.stale_last_bar(md) == ["B.NS"]
    assert sg.ticker_to_symbol("TCS.NS") == "TCS" and sg.ticker_to_symbol("TCS") == "TCS"
    assert sg.stale_symbols({"stale_prices": ["B", "C"]}) == {"B", "C"} and sg.stale_symbols({}) == set()


# ------------------------------------------------------------------ every job reacts the same way
def write_scan(folder, symbols, generated_at, as_of="2026-12-08", stale=()):
    os.makedirs(folder, exist_ok=True)
    frame = pd.DataFrame({"Symbol": symbols, "Company Name": [f"{s} Ltd" for s in symbols],
                          "Sector": [f"Sec{i % 6}" for i in range(len(symbols))], "Close": [100.0 + i for i in range(len(symbols))],
                          "RS_Rating": 80, "Liquid": True, "Series": "EQ", "Market_Cap_Cr": 5000.0})
    frame.to_csv(os.path.join(folder, "latest.csv"), index=False)
    with open(os.path.join(folder, "meta.json"), "w") as handle:
        json.dump({"as_of": as_of, "generated_at": generated_at, "rated": len(frame), "liquid": len(frame),
                   "universe": len(frame), "stale_prices": list(stale)}, handle)
    return frame


def test_weekly_and_monthly_shortlists_respect_the_guard():
    import master_engine
    import monthly_shortlist as ms
    import weekly_shortlist as ws
    seen = {}

    def fake_master(frame):
        seen["symbols"] = list(frame["Symbol"])
        out = frame.copy()
        out["Confluence_Score"], out["Tier"], out["Filter_Count"], out["In_Filters"] = 90, "A", 5, "x"
        out["TT_Score"], out["Stage"] = 8, "Stage 2"
        return out

    original = master_engine.build_master_list
    master_engine.build_master_list = fake_master
    tmp = tempfile.mkdtemp()
    try:
        symbols = [f"S{i:02d}" for i in range(30)]
        for module, name in ((ws, "weekly"), (ms, "monthly")):
            module.DATA_DIR = tmp
            module.OUT_DIR = os.path.join(tmp, name)
            module.OUT_FILE = os.path.join(module.OUT_DIR, f"{name}_shortlist.json")
            write_scan(tmp, symbols, "2026-12-08T13:00:00+05:30")             # intraday scan
            seen.clear()
            module.main()
            assert not os.path.exists(module.OUT_FILE) and not seen, f"{name}: wrote from an intraday scan"
            write_scan(tmp, symbols, "2026-12-08T17:30:00+05:30", stale=["S03", "S07"])
            module.main()
            assert "S03" not in seen["symbols"] and "S07" not in seen["symbols"] and len(seen["symbols"]) == 28
            saved = json.load(open(module.OUT_FILE))
            assert saved["snapshots"][0]["scan_date"] == "2026-12-08"
            assert {"S03", "S07"}.isdisjoint({r["Symbol"] for r in saved["snapshots"][0]["rows"]})
    finally:
        master_engine.build_master_list = original
        shutil.rmtree(tmp, ignore_errors=True)


def test_model_portfolio_respects_the_guard():
    import model_portfolio as mpf
    tmp = tempfile.mkdtemp()
    cwd = os.getcwd()
    try:
        os.chdir(tmp)                                   # the module reads and writes "data/..." relative to the working folder
        data = os.path.join(tmp, "data")
        out_file = os.path.join(data, "portfolio", "model_portfolio.json")
        symbols = [f"S{i:02d}" for i in range(25)]
        os.makedirs(os.path.join(data, "monthly"))
        snap = {"date": datetime.now(IST).date().isoformat(), "rows": [{"Symbol": s} for s in symbols[:20]]}
        json.dump({"snapshots": [snap]}, open(os.path.join(data, "monthly", "monthly_shortlist.json"), "w"))
        write_scan(data, symbols, "2026-12-08T12:00:00+05:30")
        mpf.main()
        assert not os.path.exists(out_file), "model portfolio traded on an intraday scan"
        write_scan(data, symbols, "2026-12-08T17:40:00+05:30", stale=["S05"])
        mpf.main()
        assert not os.path.exists(out_file), "model portfolio traded a stock that has no day-end price"
        write_scan(data, symbols, "2026-12-08T17:40:00+05:30", stale=["S24"])      # stale but not involved in any trade
        mpf.main()
        state = json.load(open(out_file))
        assert len(state["holdings"]) == 20
    finally:
        os.chdir(cwd)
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
