#!/usr/bin/env python3
"""Import Data Golf multi-book sportsbook odds published by 925Sports/pga-tour-data.

Data Golf's betting-tools feeds already aggregate sportsbook prices (DraftKings,
FanDuel, BetMGM, Caesars, BetRivers/unibet, Bovada, Bet365, Pinnacle, BetOnline,
Betway, ...) and pga-tour-data refreshes them on GitHub Actions, so this repo can
reuse the published CSVs without a Data Golf key:

  https://raw.githubusercontent.com/925Sports/pga-tour-data/main/data/dg_outrights.csv
  https://raw.githubusercontent.com/925Sports/pga-tour-data/main/data/dg_matchups.csv

Outputs (long format, one row per book price):
  data/sportsbooks/dg_outrights_books.csv
  data/sportsbooks/dg_matchups_books.csv

These feeds describe the current / most recent Data Golf event. Between events
(e.g. late December) they still hold the last event's closing prices, so each row
keeps Data Golf's own last_updated and the event name.
"""
from __future__ import annotations

import argparse
import csv
import io
from datetime import datetime, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from props_common import (  # noqa: E402
    rel_path,
    DATA, FetchError, HttpClient, STATUS_ERROR, STATUS_OFF_SEASON, STATUS_OK,
    commit_rows, record_status, utc_now_iso,
)

BASE = "https://raw.githubusercontent.com/925Sports/pga-tour-data/main/data"
OUTRIGHTS_URL = f"{BASE}/dg_outrights.csv"
MATCHUPS_URL = f"{BASE}/dg_matchups.csv"
OUTPUT_DIR = DATA / "sportsbooks"
OUTRIGHTS_OUT = OUTPUT_DIR / "dg_outrights_books.csv"
MATCHUPS_OUT = OUTPUT_DIR / "dg_matchups_books.csv"

# Data Golf model columns are kept but labelled as model prices, not sportsbooks.
MODEL_BOOKS = {"dg_baseline", "dg_baseline_history_fit", "datagolf"}
OUTRIGHT_META = {"tour", "event_name", "market", "last_updated", "dg_id", "player_name", "synced_at"}
MATCHUP_META = {
    "tour", "event_name", "market", "last_updated", "p1_dg_id", "p1_player_name",
    "p2_dg_id", "p2_player_name", "ties", "synced_at",
}

BOOK_LABELS = {
    "draftkings": "DraftKings", "fanduel": "FanDuel", "betmgm": "BetMGM", "caesars": "Caesars",
    "bet365": "Bet365", "pinnacle": "Pinnacle", "bovada": "Bovada", "betonline": "BetOnline",
    "betway": "Betway", "unibet": "Unibet", "williamhill": "William Hill", "pointsbet": "PointsBet",
    "betcris": "BetCRIS", "betrivers": "BetRivers", "espnbet": "ESPN Bet", "circa": "Circa",
    "dg_baseline": "Data Golf baseline", "dg_baseline_history_fit": "Data Golf baseline (history fit)",
    "datagolf": "Data Golf",
}

OUTRIGHT_FIELDS = [
    "source", "tour", "event_name", "market", "dg_id", "player_name", "book", "book_type",
    "odds_american", "last_updated", "source_synced_at", "scraped_at",
]
MATCHUP_FIELDS = [
    "source", "tour", "event_name", "market", "p1_dg_id", "p1_player_name", "p2_dg_id",
    "p2_player_name", "ties", "book", "book_type", "p1_odds_american", "p2_odds_american",
    "tie_odds_american", "last_updated", "source_synced_at", "scraped_at",
]
OUTRIGHT_REQUIRED = ["player_name", "book", "odds_american"]
MATCHUP_REQUIRED = ["p1_player_name", "p2_player_name", "book"]


def book_label(book: str) -> str:
    return BOOK_LABELS.get(book, book.replace("_", " ").title())


def flip_name(name: str) -> str:
    """'Scheffler, Scottie' -> 'Scottie Scheffler'."""
    name = (name or "").strip()
    if "," in name:
        last, first = name.split(",", 1)
        return f"{first.strip()} {last.strip()}".strip()
    return name


def read_feed(text: str, required_cols: set[str], what: str) -> tuple[list[str], list[dict]]:
    head = (text or "").lstrip()[:200].lower()
    if not head or head.startswith("<"):
        raise ValueError(f"{what}: empty or HTML response")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    fields = list(reader.fieldnames or [])
    missing = required_cols - set(fields)
    if missing:
        raise ValueError(f"{what}: missing columns {sorted(missing)}")
    return fields, list(reader)


def parse_outrights(text: str, scraped_at: str) -> list[dict]:
    fields, rows = read_feed(text, {"player_name", "market", "event_name"}, "dg_outrights.csv")
    books = [f for f in fields if f not in OUTRIGHT_META]
    out = []
    for r in rows:
        for book in books:
            odds = (r.get(book) or "").strip()
            if not odds:
                continue
            out.append({
                "source": "Data Golf",
                "tour": r.get("tour") or "",
                "event_name": r.get("event_name") or "",
                "market": r.get("market") or "",
                "dg_id": r.get("dg_id") or "",
                "player_name": flip_name(r.get("player_name") or ""),
                "book": book_label(book),
                "book_type": "model" if book in MODEL_BOOKS else "sportsbook",
                "odds_american": odds,
                "last_updated": r.get("last_updated") or "",
                "source_synced_at": r.get("synced_at") or "",
                "scraped_at": scraped_at,
            })
    return out


def parse_matchups(text: str, scraped_at: str) -> list[dict]:
    fields, rows = read_feed(text, {"p1_player_name", "p2_player_name", "market"}, "dg_matchups.csv")
    books = []
    for f in fields:
        if f in MATCHUP_META:
            continue
        for suffix in ("_p1", "_p2", "_tie"):
            if f.endswith(suffix):
                b = f[: -len(suffix)]
                if b not in books:
                    books.append(b)
                break
    out = []
    for r in rows:
        for book in books:
            p1 = (r.get(f"{book}_p1") or "").strip()
            p2 = (r.get(f"{book}_p2") or "").strip()
            tie = (r.get(f"{book}_tie") or "").strip()
            if not (p1 or p2):
                continue
            out.append({
                "source": "Data Golf",
                "tour": r.get("tour") or "",
                "event_name": r.get("event_name") or "",
                "market": r.get("market") or "",
                "p1_dg_id": r.get("p1_dg_id") or "",
                "p1_player_name": flip_name(r.get("p1_player_name") or ""),
                "p2_dg_id": r.get("p2_dg_id") or "",
                "p2_player_name": flip_name(r.get("p2_player_name") or ""),
                "ties": r.get("ties") or "",
                "book": book_label(book),
                "book_type": "model" if book in MODEL_BOOKS else "sportsbook",
                "p1_odds_american": p1,
                "p2_odds_american": p2,
                "tie_odds_american": tie,
                "last_updated": r.get("last_updated") or "",
                "source_synced_at": r.get("synced_at") or "",
                "scraped_at": scraped_at,
            })
    return out


STALE_AFTER_DAYS = 4


def snapshot_age_note(rows: list[dict], now: datetime | None = None) -> str | None:
    """Note when Data Golf's own last_updated is old (feed still holds a finished event)."""
    stamps = []
    for r in rows:
        raw = (r.get("last_updated") or "").replace(" UTC", "").strip()
        try:
            stamps.append(datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc))
        except ValueError:
            continue
    if not stamps:
        return None
    newest = max(stamps)
    now = now or datetime.now(timezone.utc)
    age = (now - newest).total_seconds() / 86400
    if age > STALE_AFTER_DAYS:
        events = sorted({r.get("event_name") or "" for r in rows})
        return (f"Data Golf prices last updated {newest:%Y-%m-%d %H:%M} UTC ({age:.0f} days ago) for "
                f"{', '.join(e for e in events if e)}; snapshot of the last event, not live odds")
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    print("Fetching Data Golf multi-book odds (via pga-tour-data)...")
    client = HttpClient(headers={"Accept": "text/plain, text/csv, */*"}, min_interval=0.3)
    scraped_at = utc_now_iso()
    files = [rel_path(OUTRIGHTS_OUT), rel_path(MATCHUPS_OUT)]
    notes: list[str] = []
    total = 0
    errors = 0
    empties = 0
    parsed_rows: list[dict] = []
    feeds = [
        ("outrights", OUTRIGHTS_URL, parse_outrights, OUTRIGHTS_OUT, OUTRIGHT_FIELDS, OUTRIGHT_REQUIRED),
        ("matchups", MATCHUPS_URL, parse_matchups, MATCHUPS_OUT, MATCHUP_FIELDS, MATCHUP_REQUIRED),
    ]
    for name, url, parser, out, fields, required in feeds:
        try:
            rows = parser(client.get_text(url), scraped_at)
        except (FetchError, ValueError) as exc:
            errors += 1
            notes.append(f"{name}: {str(exc)[:200]}")
            print(f"  {name}: ERROR {str(exc)[:160]}; kept existing {out.name}")
            continue
        parsed_rows.extend(rows)
        if not rows:
            empties += 1
            print(f"  {name}: 0 priced rows; kept existing {out.name}")
            continue
        _, note = commit_rows(out, rows, fields, required, args.dry_run)
        total += len(rows)
        events = sorted({f"{r['event_name']} ({r['last_updated']})" for r in rows})
        books = sorted({r["book"] for r in rows if r["book_type"] == "sportsbook"})
        notes.append(f"{name}: {note}; events: {', '.join(events)}; books: {', '.join(books)}")
        print(f"  {name}: {note}; events: {', '.join(events)}")
        if note.startswith("refused"):
            errors += 1

    if errors:
        status = STATUS_ERROR
    elif total == 0 and empties:
        status = STATUS_OFF_SEASON
        notes.append("Data Golf feeds answered normally but contain no sportsbook prices")
    else:
        status = STATUS_OK
    age_note = snapshot_age_note(parsed_rows)
    if age_note:
        notes.append(age_note)
        print(f"  note: {age_note}")
    record_status("sportsbooks", status, total, notes, files, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
