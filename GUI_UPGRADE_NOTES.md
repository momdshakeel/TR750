# GUI upgrade notes

## Files to upload to your repository root
| File | Status |
|---|---|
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
- No scan, filter, shortlist, portfolio, MF or Quant Momentum logic was touched.

## Rollback
Restore your previous `app.py` and delete `shell.py`.
