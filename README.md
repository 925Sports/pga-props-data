# pga-props-data

PGA props data from PrizePicks, Underdog, Kalshi, Polymarket, FanDuel, Sleeper, and Data Golf multi-book sportsbook odds.

## Layout

| Path | Contents |
| --- | --- |
| `data/prizepicks/prizepicks_golf.csv` | PrizePicks golf projections (PGA, LPGA, LIV, Euro) |
| `data/underdog/underdog_lines.csv` | Underdog golf over/under lines |
| `data/kalshi/<series>.csv` | Kalshi markets per golf series (last non-empty snapshot) |
| `data/kalshi/kxpgatour.csv` | Kalshi `KXPGATOUR` tournament-winner markets |
| `data/kalshi/all_kalshi.csv` | Kalshi golf markets that were open on the latest successful fetch |
| `data/polymarket/polymarket_golf.csv` | Polymarket golf prediction markets (one row per outcome; prices are 0-1 probabilities) |
| `data/fanduel/fanduel_golf.csv` | FanDuel Sportsbook golf markets (one row per runner, American + decimal odds) |
| `data/sportsbooks/dg_outrights_books.csv` | Data Golf outrights (win, top 5, top 10, ...) split into one row per sportsbook price |
| `data/sportsbooks/dg_matchups_books.csv` | Data Golf matchups split into one row per sportsbook price |
| `data/sleeper/sleeper_golf.csv` | Sleeper Picks golf player lines (created once Sleeper posts golf lines) |
| `data/summary/all_books_summary.csv` | All sources normalized into one long table for cross-book comparison |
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
- **Polymarket**: `https://gamma-api.polymarket.com/events?tag_id=100219&closed=false` (Golf tag, paged). Public, no key. Yes/No markets are one row; two-way markets such as TGL matches are one row per team.
- **FanDuel**: `https://sbapi.nj.sportsbook.fanduel.com/api/content-managed-page?page=SPORT&eventTypeId=3` (Golf), plus `/api/competition-page?competitionId=...` for competitions whose markets are not on the sport page (e.g. TGL). Public; the `_ak` value is the website's own public app key. DraftKings Sportsbook and Pick6 returned HTTP 403 Access Denied from this environment, so DraftKings prices come through the Data Golf feed instead.
- **Data Golf multi-book odds** (`sportsbooks`): `dg_outrights.csv` and `dg_matchups.csv` published by `925Sports/pga-tour-data`, which already combine DraftKings, FanDuel, BetMGM, Caesars, Bet365, Pinnacle, Bovada, BetOnline, Betway, Unibet, William Hill, PointsBet and BetCRIS. No Data Golf key is needed here. These feeds follow the current/last Data Golf event, so between events they hold that event's closing prices; `last_updated` is kept on every row and `source_status.json` notes when it is more than 4 days old.
- **Sleeper**: `https://api.sleeper.app/lines/available`, filtered to golf, with names from `https://api.sleeper.app/players/golf`. Public, no key. In late December the board had no golf lines, so the source reports `off_season_empty`.

Not added: ParlayPlay (HTTP 403), Betr and Chalkboard (no public props endpoint found).

## Workflow

`Update PGA Props Data` runs `scripts/fetch_all.py`, which now also runs the Polymarket, FanDuel, Data Golf multi-book and Sleeper fetchers and then rebuilds `data/summary/all_books_summary.csv`. It runs every 30 minutes and on pushes to `main` that touch scripts. Runs share the `pga-props-data-main` concurrency group. Commits are pushed with `scripts/safe_push.sh`, which rebases with conflict handling, retries, and refuses to push to `main` from any other branch.
