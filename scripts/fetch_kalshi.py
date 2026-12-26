#!/usr/bin/env python3
"""Fetch Kalshi golf markets from the public Trade API (no auth needed).

Changes vs. the original fetcher:
- Uses https://api.elections.kalshi.com/trade-api/v2 (external-api.kalshi.com now
  answers 403 "ip_blocked" from some networks and 429 from Actions runners).
- Queries only golf series (series_ticker=...), never the full market list.
- Spaces requests out and retries 429/5xx with exponential backoff + jitter,
  honoring Retry-After.
- Never replaces a saved CSV with an empty result: a series with no open markets
  keeps its last snapshot, and a failed series keeps its file.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from props_common import (  # noqa: E402
    rel_path,
    DATA, FetchError, HttpClient, STATUS_ERROR, STATUS_OFF_SEASON, STATUS_OK,
    commit_rows, read_csv_rows, record_status, utc_now_iso,
)

BASE_URLS = [
    "https://api.elections.kalshi.com/trade-api/v2",
    "https://external-api.kalshi.com/trade-api/v2",
]

# Golf series worth tracking for props. Each is queried with series_ticker so we
# never page through every market on Kalshi.
SERIES = [
    "KXPGATOUR",
    "KXPGAROUNDSCORE",
    "KXPGAWIN",
    "KXPGATOP5",
    "KXPGATOP10",
    "KXPGATOP20",
    "KXPGATOP40",
    "KXPGAR1LEAD",
    "KXPGAR2LEAD",
    "KXPGAR3LEAD",
    "KXPGAMAKECUT",
    "KXPGAH2H",
    "KXPGA3BALL",
    "KXPGABIRDIES",
    "KXPGAROUNDBIRDIES",
    "KXPGAGOLFERSCORE",
    "KXDPWTH2H",
    "KXLIVTOUR",
    "KXLPGATOUR",
]

OUTPUT_DIR = DATA / "kalshi"
ALL_PATH = OUTPUT_DIR / "all_kalshi.csv"

FIELDS = [
    "source", "series", "ticker", "event_ticker", "title", "yes_bid", "yes_ask",
    "last_price", "volume", "open_interest", "close_time", "status", "scraped_at",
]
REQUIRED = ["ticker", "title"]
MAX_PAGES = 20


def _first(m: dict, *keys):
    for k in keys:
        v = m.get(k)
        if v not in (None, ""):
            return v
    return ""


def market_to_row(m: dict, series: str, scraped_at: str) -> dict:
    event = m.get("event_ticker") or ""
    return {
        "source": "Kalshi",
        "series": series or (event.split("-")[0] if event else ""),
        "ticker": m.get("ticker"),
        "event_ticker": event,
        "title": m.get("title") or m.get("yes_sub_title") or "",
        "yes_bid": _first(m, "yes_bid_dollars", "yes_bid"),
        "yes_ask": _first(m, "yes_ask_dollars", "yes_ask"),
        "last_price": _first(m, "last_price_dollars", "last_price"),
        "volume": _first(m, "volume_fp", "volume"),
        "open_interest": _first(m, "open_interest_fp", "open_interest"),
        "close_time": m.get("close_time") or "",
        "status": m.get("status") or "",
        "scraped_at": scraped_at,
    }


def fetch_series(client: HttpClient, base_url: str, series: str, status: str = "open", limit: int = 1000) -> list[dict]:
    """All markets for one series, following cursors. Raises FetchError on failure."""
    markets: list[dict] = []
    cursor = None
    seen_cursors = set()
    for _ in range(MAX_PAGES):
        params = {"series_ticker": series, "status": status, "limit": limit}
        if cursor:
            params["cursor"] = cursor
        data = client.get_json(f"{base_url}/markets", params=params)
        if not isinstance(data, dict) or "markets" not in data:
            raise FetchError(f"unexpected Kalshi payload for {series}")
        batch = data.get("markets") or []
        markets.extend(m for m in batch if isinstance(m, dict))
        cursor = data.get("cursor")
        if not cursor or not batch or cursor in seen_cursors:
            break
        seen_cursors.add(cursor)
    return markets


def pick_base_url(client: HttpClient, series: str) -> tuple[str | None, list[dict] | None, list[str]]:
    notes = []
    for base in BASE_URLS:
        try:
            return base, fetch_series(client, base, series), notes
        except FetchError as exc:
            notes.append(f"{base}: {exc}")
            continue
    return None, None, notes


def write_all_current(current_rows: list[dict], complete: bool, dry_run: bool) -> str:
    """all_kalshi.csv holds the golf markets that are open right now.

    Per-series files keep their last non-empty snapshot, but the combined file is
    rebuilt from this run's open markets so closed markets do not linger as if
    they were live. If any series failed, or nothing is open, the existing file
    is kept.
    """
    if not complete:
        return "all_kalshi.csv: some series failed; kept existing combined file"
    if not current_rows:
        return "all_kalshi.csv: no open golf markets; kept existing combined file"
    _, note = commit_rows(ALL_PATH, current_rows, FIELDS, REQUIRED, dry_run)
    return f"all_kalshi.csv: {note}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    print("Fetching Kalshi...")
    client = HttpClient(min_interval=0.6, max_retries=5, backoff_base=2.0)
    notes: list[str] = []
    scraped_at = utc_now_iso()

    base, first_markets, pick_notes = pick_base_url(client, SERIES[0])
    if base is None:
        notes.extend(pick_notes)
        print("  Kalshi error: no reachable API host; keeping existing files")
        for n in pick_notes:
            print(f"    {n}")
        record_status("kalshi", STATUS_ERROR, 0, notes, dry_run=args.dry_run)
        return 0
    if base != BASE_URLS[0]:
        notes.append(f"primary host unavailable, used {base}")

    results: dict[str, list[dict] | None] = {SERIES[0]: first_markets}
    errors: dict[str, str] = {}
    for series in SERIES[1:]:
        try:
            results[series] = fetch_series(client, base, series)
        except FetchError as exc:
            results[series] = None
            errors[series] = str(exc)

    total = 0
    ok_series = 0
    files = []
    current_rows: list[dict] = []
    for series, markets in results.items():
        path = OUTPUT_DIR / f"{series.lower()}.csv"
        if markets is None:
            print(f"  {series}: ERROR {errors[series][:140]}; kept existing file")
            notes.append(f"{series}: {errors[series][:200]}")
            continue
        ok_series += 1
        rows = [market_to_row(m, series, scraped_at) for m in markets]
        current_rows.extend(rows)
        total += len(rows)
        if not rows:
            print(f"  {series}: 0 open markets; kept existing file")
            continue
        _, note = commit_rows(path, rows, FIELDS, REQUIRED, args.dry_run)
        print(f"  {series}: {note}")
        files.append(rel_path(path))

    print(f"  {write_all_current(current_rows, not errors, args.dry_run)}")
    files.append(rel_path(ALL_PATH))
    print(f"  Kalshi done. open markets: {total}; series ok: {ok_series}/{len(SERIES)}; "
          f"requests: {client.calls}; retries: {client.retries}")

    if errors and ok_series == 0:
        status = STATUS_ERROR
    elif errors:
        status = STATUS_ERROR
        notes.append(f"{len(errors)} series failed; their files were kept")
    elif total == 0:
        status = STATUS_OFF_SEASON
        notes.append("every golf series answered normally with 0 open markets; last snapshots kept")
    else:
        status = STATUS_OK
    record_status("kalshi", status, total, notes, files, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
