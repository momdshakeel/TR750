# GUI upgrade notes

## Files to upload to your repository root
| File | Status |
|---|---|
| `nse500_rs_rating.py` | **changed** (speed-only: caches the benchmark download used by the chart; no scan or rating math touched) |
| `momentum_portfolio.py`, `.github/workflows/momentum_portfolio.yml`, `tests/test_momentum_portfolio.py` | **new** (Momentum Portfolio) |
| `scan_guard.py`, `tests/test_scan_guard.py` | **new** (day-end close guard) |
| `build_data.py`, `model_portfolio.py`, `weekly_shortlist.py`, `monthly_shortlist.py` | **changed** (day-end close guard only) |
| `ui.py` | **changed** (date display format in the K-line chart and in table date columns; `DATE_YEAR_DIGITS` switch) |
| `app.py` | **changed** (sidebar replaced by the top bar + Settings menu, new Overview screen, panel wrapper, footer) |
| `shell.py` | **new** (all CSS and small HTML builders for the new look) |
| `README.md`, `SETUP_NEW_REPO.md` | updated text only |
| everything else | identical to what you sent; no need to re-upload |

Keep your existing `table_component/` folder (it was not in the files I received), `.github/workflows/`, `.streamlit/` and `data/`.

## What changed in app.py
- Sidebar removed. Its filters moved, unchanged, into **Settings** (same widget keys, so saved sessions keep working).
- Screen navigation moved into three dropdowns: **All Scans**, **List & Portfolio**, **Research & Help**. They set the same
  `screen_tab` state as before, and show live counts.
- New first screen **All Scans Overview** (landing page): six clickable scan cards, breadth, signals, Momentum Leader preview, sector table.
- Every other screen sits in one rounded panel with a **Back to overview** button; the (i) rule tooltips, List / Strength map toggle and
  Customize columns are all kept.
- `use_container_width=True` replaced by `width="stretch"` (the old argument is deprecated).
- Removed the blinking "Data to <date>" pill from the top bar (the date is already in the Overview data-status card); the search box uses the freed space.
- "Notes & limitations", "Disclaimer & data sources" and the footer band now appear on the **All Scans Overview** page only. The disclaimer text itself is unchanged.
- No scan, filter, shortlist, portfolio, MF or Quant Momentum logic was touched.

## Rollback
Restore your previous `app.py` and delete `shell.py`.

## Date display: "Mon 01-12-2026"
- K-line chart: the hover popup on the time axis, the top legend readout and the Date-range tool label now show `Tue 01-12-2026`.
  Monthly bars show `12-2026`. Axis tick labels keep the library default.
- Tables: date columns (Selection date, Trade date, Portfolio date, Scan date, Darvas dates) show the same format; sorting still uses the real date.
- Captions, the Overview hero, shortlist/portfolio dates and selectors use the same format.
- Display only: CSV downloads, saved JSON/CSV data and all calculations still use ISO dates (YYYY-MM-DD).
- For a 2-digit year (`Mon 01-12-26`) set `DATE_YEAR_DIGITS = 2` near the top of `ui.py`.

## Clearer menu highlight and stronger text (CSS only)
- The menu of the screen you are on (All Scans / List & Portfolio / Research & Help) is a solid accent pill with high-contrast text.
  A menu that is open (including Settings) uses the same solid highlight. The selected item inside an open menu has a tinted row,
  a left accent bar and a solid icon tile.
- Secondary text is darker in the light theme (and slightly brighter in the dark theme): captions, descriptions, table headers and cells,
  chart legend and footer text. See `MUTED` in `_THEMES` at the top of `ui.py` to adjust it.
- Dark theme: the stock search box and the yellow notice banner are now readable.
- Files changed in this step: `ui.py` and `shell.py` only. No calculations or data code touched.

## K-line chart default type: HLC bars
- The chart now opens as **HLC bars** (High-Low bar with a close tick) instead of Japanese candlesticks.
- The chart-type dropdown still offers Candles, Hollow, OHLC bars, HLC bars and Line; choose any time. Each chart opens as HLC bars again.
- Only `ui.py` changed. To revert, remove ` selected` from the HLC option in the `ctype` dropdown and put it on the Candles option, and delete the `setType($('ctype').value)` line.

## K-line chart: SMA 10 / SMA 20 cross arrows
- New chip **SMA 10/20 cross** (default ON) in the chart's chip row.
- **Dark green up arrow** (below the bar's low): SMA 10 crosses from below to above SMA 20.
- **Dark red down arrow** (above the bar's high): SMA 10 crosses from above to below SMA 20.
- Works on Daily, Weekly and Monthly bars (each timeframe uses its own bars). The cross is marked on the first bar closing on the other side.
- Display only: computed in the browser from the bars already on the chart. Nothing is saved; no scan or calculation code changed.
- In the dark theme the arrows use brighter green / red so they stay visible.
- Only `ui.py` changed. To remove: delete the `t_cross` chip, the `MP_CROSS` indicator block and the `cross` entries.

## Chart dialog: search box, Previous / Next, faster loading
- The static title at the top of the chart dialog is replaced by a **search box** (rated Nifty Total Market stocks only). Pick another name and the
  same dialog redraws for that stock; no need to close it and click the (i) button again.
- **◀ ▶ buttons** step through the list you opened the chart from (Top Picks, Master List, ...), in the order shown in that table, with a
  "3 of 46 · Top Picks" counter. If you jump to a stock that is not in that list (or open from the top-bar search) the arrows step through all rated stocks A-Z.
- **Speed:** the chart payload is cached per stock for an hour, the next two and previous stocks are loaded quietly in the background, and the
  Nifty benchmark index is downloaded once an hour instead of once per chart.
- The dialog panel now follows the light/dark theme (it used to stay white in dark mode).
- Files changed: `app.py`, `ui.py` and `nse500_rs_rating.py` (only a one-hour memo of the benchmark download inside `download_chart_history`;
  same data, same results, no scan or rating calculation touched).
- To revert: restore the previous `app.py`, `ui.py`, `nse500_rs_rating.py`.

## New: Momentum Portfolio (paper, 20 stocks, Rs 5,00,000, no costs)
New files: `momentum_portfolio.py`, `.github/workflows/momentum_portfolio.yml`, `tests/test_momentum_portfolio.py`.
Changed (additive only): `app.py` (new screen, menu entry, loader) and `ui.py` (new table columns). No scan, rating, shortlist or model-portfolio code was touched.

Rules
- Universe: liquid, rated, EQ-series stocks, market cap >= Rs 500 cr, positive 12-1 month return, price above the 200-day average.
- Ranking as of the last trading day of the previous month (no look-ahead): 35% return/risk (12-1 return / volatility), 25% 6-month return,
  20% smoothness, 20% nearness to the 52-week high; ties by RS Rating. Top 40 = candidates.
- 20 holdings, equal weight (5%), whole shares, filled at the first-trading-day close of the saved scan. Keep holdings still in the top 40,
  sell the rest, fill freed slots with the best-ranked unheld candidates (max 5 per sector; a stock priced above one Rs 25,000 slot is skipped).
- Changes under 1% of portfolio value are not traded. No brokerage, slippage or taxes.
- The job also marks the portfolio to market every weekday and stores the Nifty 500 level for the comparison chart.

How to start
1. Upload the files, then Actions -> **Momentum portfolio** -> Run workflow (builds the first portfolio on any day, about 3-6 minutes).
2. Reboot the app. Open List & Portfolio -> Momentum Portfolio.
The workflow runs every weekday at 7:15 pm IST (after the Daily scan) and only trades on the first scan of a new month.
If Yahoo fails on a rebalance day the saved portfolio is left untouched and the next day's run retries (flagged as late).
Optional: `MOMENTUM_PORTFOLIO_CAPITAL` (first run only) and `MOMENTUM_REBALANCE_NOW=1` (extra rebalance) environment variables.
Run the tests with `python tests/test_momentum_portfolio.py`.

## Day-end close guard (portfolios and shortlists use completed-session closes only)
Cause found: the daily scan saved whatever last bar Yahoo returned. Run while the market is open (for example a manual run), that bar is a
LIVE price stored as the day's close; and when Yahoo has not posted a stock's final bar yet, yesterday's close was silently carried forward.
Every price used by the Momentum Portfolio, Model Portfolio and the weekly / monthly shortlists comes from that scan.

New file: `scan_guard.py`. Changed: `build_data.py`, `momentum_portfolio.py`, `model_portfolio.py`, `weekly_shortlist.py`, `monthly_shortlist.py`
(plus `app.py` / `ui.py` for the clearer screen). No scoring, rating or ranking formula changed.
- `build_data.py` (daily scan): if it runs before 16:30 IST on a trading day, today's unfinished bar is dropped and the scan uses the last
  completed session. After the close nothing changes. Stocks with no final bar are listed in `data/meta.json` as `stale_prices`.
- All four jobs now refuse to trade or record prices from a scan written before 16:30 IST on its own date (they print why and wait for the next
  end-of-day scan), and never use a stock listed in `stale_prices`:
  momentum portfolio (not ranked, not bought; a needed sale postpones the rebalance), model portfolio (waits if a needed stock is stale),
  weekly / monthly shortlists (stale stocks left out of that list).
- Momentum Portfolio screen: holdings now show **Buy date**, **Buy price** (day-end close on the buy date) and **Day-end close** (latest completed
  session) separately, and the screen states the price basis.
- Set `ALLOW_INTRADAY_SCAN=1` only for testing; it switches the time check off.

Rebuild anything created from a live scan
1. Delete `data/momentum/momentum_portfolio.json` (GitHub: open the file, trash icon, commit). Same for `data/portfolio/model_portfolio.json` if its buy prices look wrong.
2. After 4:30 pm IST run **Daily scan** once, then **Momentum portfolio** (and **Model portfolio**). Re-running **Weekly / Monthly shortlist** the same day replaces that snapshot.
3. Quick check: in `data/meta.json` the `generated_at` time must be after 16:30 IST on the `as_of` date.
Tests: `python tests/test_scan_guard.py` and `python tests/test_momentum_portfolio.py`.

## Chart remembers your settings across stocks
- The chart now remembers which chips are on or off (SMA 10/20/50/150/200, SMA 10/20 cross, Volume, RS line, VCP, Base, Darvas), the chart type
  (HLC bars / Candles / ...), the timeframe (D / W / M) and the range (3M ... 5Y).
- Switch a chip off and it stays off when you press the Next / Previous arrows, pick another stock in the search box, or close the chart and open
  another one. It is kept in memory while the page is open and in the browser's storage (key `mp_chart_prefs_v1`), so it also survives a page reload.
- First visit (or a fresh browser) still starts with everything on, HLC bars, Daily, 1Y. Drawings keep their own per-stock storage as before.
- Only `ui.py` changed. To clear the remembered settings, clear the site data for the app in your browser.

## Chart dialog: Maximize / Restore button
- A button next to the dialog's close (x) button: the expand icon maximizes the chart dialog to fill the browser window; the same button
  (now a compress icon) restores the normal size. The chart is also made taller to use the extra room.
- Works with everything else: the search box, the previous / next arrows, the remembered chip settings and the base-history tables below the chart.
- Maximize is remembered for the session, so the next chart you open stays maximized until you press Restore. On phones the button is hidden because the
  dialog is already almost full-screen.
- Files changed: `app.py` and `ui.py` only (`ui.chart_explorer` has a new optional `fit` argument). To remove it, restore the previous two files.

### Maximize fix: tables below the chart
- When maximized, the content area of the dialog now scrolls inside the full-window dialog, so Base history, VCP pivot boxes and Darvas boxes are reachable.
- The search box, previous / next arrows and the maximize / close buttons stay pinned at the top while you scroll.
- A new **▼ Tables** chip appears in the chart's toolbar while maximized: one click jumps to the tables below the chart.
- Note: the mouse wheel over the chart itself zooms the chart; to scroll the dialog use the wheel over the tables, the ▼ Tables chip, or the scrollbar.
- Files: `app.py` and `ui.py`.

## K-line chart: HVE / HVY / HVQ volume milestones (port of the TradingView Pine script)
- New chip **HVE/HVY/HVQ** in the chart's chip row (default OFF). It switches with the plain **Volume** chip: turning one on turns the other off, so you
  always see one volume pane. The choice is remembered like the other chips (next stock, search box, arrows, reload).
- Rules, ported bar for bar: HVE = volume above every earlier bar in the loaded history; HVY = highest volume of the last 252 bars (not HVE);
  HVQ = highest of the last 63 bars (not HVE / HVY); bars above the 50-bar volume average are tinted; the rest are grey. A yellow 50-bar average line is drawn.
- Colours as in the script: HVE neon green / red, HVY blue / purple, HVQ sky blue / orange (up / down bars). Labels HVE (black), HVY (navy), HVQ (teal);
  HVQ labels are only drawn when zoomed in enough to stay readable. The hover legend shows volume, the average and the milestone tag.
- Works on Daily, Weekly and Monthly: bars of the selected timeframe are counted, exactly as TradingView does. With about 5 years of history loaded, weekly
  charts can show HVY only in the last few bars and monthly charts show no HVY / HVQ (the windows need 252 / 63 bars). "Ever" = the loaded history.
- Alerts (`alertcondition`) are TradingView-only and are not ported.
- Verified against an independent re-implementation of the Pine logic on D / W / M data, HVY and tie cases, and 60 random series: no differences.
- Files changed: `ui.py` only.

## K-line chart: hover info box
- Hover any candle and a small box appears next to the cursor with that candle's values: the date, close and change, then one row per ACTIVE chip, each
  with its chart colour: SMA 10 / 20 / 50 / 150 / 200, RS line (% vs the index since the chart start, plus a marker when the RS line is at a new high),
  and volume in Lakh (L) or Crore (Cr) with the 50-bar volume average and today's volume as a multiple of it. With the HVE/HVY/HVQ pane on, the
  milestone tag (HVE / HVY / HVQ) is shown too. A row disappears as soon as its chip is switched off.
- New chip **Hover info** (default on) to switch the box off. It is remembered like the other chips.
- Values are computed from the bars of the selected timeframe (D / W / M), so weekly and monthly charts show weekly / monthly averages.
- The box flips to the left near the right edge, stays inside the window, hides when the mouse leaves the chart or while a drawing tool is active.
- Display only; computed in the browser. Verified against pandas (SMAs, volume average, volume formatting) on daily and weekly bars.
- Files changed: `ui.py` only.
