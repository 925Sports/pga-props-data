# pga-props-data

PGA props data from PrizePicks, Underdog, and Kalshi.

## Layout

| Path | Contents |
| --- | --- |
| `data/prizepicks/prizepicks_golf.csv` | PrizePicks golf projections (PGA, LPGA, LIV, Euro) |
| `data/underdog/underdog_lines.csv` | Underdog golf over/under lines |
| `data/kalshi/<series>.csv` | Kalshi markets per golf series (last non-empty snapshot) |
| `data/kalshi/kxpgatour.csv` | Kalshi `KXPGATOUR` tournament-winner markets |
| `data/kalshi/all_kalshi.csv` | Kalshi golf markets that were open on the latest successful fetch |
| `data/source_status.json` | Latest fetcher result per source |
| `data/freshness.json` | Per-file status, row counts, and last real update |

## Running

```bash
pip install requests pytest
python -m pytest -q
python scripts/fetch_all.py            # fetch, validate, write, refresh freshness
python scripts/fetch_all.py --dry-run  # fetch and validate only
```

## Status values

- `ok`: the source returned rows.
- `off_season_empty`: the source answered normally but has no golf props right now. The saved CSV is kept as-is and its `scraped_at` is not touched.
- `error`: the request failed (HTTP error, bad payload) or the saved rows are unusable (for example blank columns). The saved CSV is kept.
- `stale` (Kalshi series files): that series has no open markets right now, so the file is its last snapshot.

## Write safety

Fetchers validate rows before writing (required columns must be populated, no HTML error pages), write to a temp file and rename it into place, and never replace a saved CSV with an empty or blank result. A rewrite is skipped when only `scraped_at` changed.

## Sources

- **Underdog**: `https://api.underdogfantasy.com/v1/over_under_lines`. The old `/beta/v3` endpoint returns HTTP 426. Lines are joined to `appearances`, `players`, and `games`/`solo_games`, and only golf sports are kept.
- **Kalshi**: `https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=...`, one golf series at a time, with request spacing and backoff on 429 (`external-api.kalshi.com` is the fallback host).
- **PrizePicks**: `https://partner-api.prizepicks.com/projections?league_id=`, leagues 1 (PGA), 256 (LPGA), 228 (LIV), 131 (Euro).

## Workflow

`Update PGA Props Data` runs every 30 minutes and on pushes to `main` that touch scripts. Runs share the `pga-props-data-main` concurrency group. Commits are pushed with `scripts/safe_push.sh`, which rebases with conflict handling, retries, and refuses to push to `main` from any other branch.
