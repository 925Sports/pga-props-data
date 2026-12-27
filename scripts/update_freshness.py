#!/usr/bin/env python3
"""Write data/freshness.json for the props CSVs.

Per file:
  status                  ok | off_season_empty | error | stale | empty
  rows                    data rows currently in the file
  last_non_empty_update   scraped_at inside the file when the rows carry real data;
                          null when the saved rows are blank/corrupt
  source_status           what the source's fetcher reported on its latest run
  source_checked_at       when that fetcher last ran
  notes                   warnings (blank columns, error text, kept last snapshot, ...)

The fetcher status comes from data/source_status.json. A file is never reported
"ok" just because a run happened: blank Underdog columns or an old snapshot are
called out explicitly.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import props_common  # noqa: E402
from props_common import DATA, STATUS_PATH, atomic_write_json, load_status, read_csv_rows, utc_now_iso  # noqa: E402

OUT = DATA / "freshness.json"

SOURCES = {
    "kalshi": "kalshi",
    "prizepicks": "prizepicks",
    "underdog": "underdog",
    "polymarket": "polymarket",
    "fanduel": "fanduel",
    "sportsbooks": "sportsbooks",
    "sleeper": "sleeper",
}

# data/summary/all_books_summary.csv is rebuilt from the saved source CSVs.
DERIVED_DIRS = {"summary"}

# Columns that must be populated for the saved rows to count as real data.
CONTENT_COLUMNS = {
    "underdog": ["player_id", "stat_type", "line"],
    "prizepicks": ["player_name", "stat_type", "line_score"],
    "kalshi": ["ticker", "title"],
    "polymarket": ["market_id", "question"],
    "fanduel": ["runner_name", "american_odds"],
    "sportsbooks": ["book"],
    "sleeper": ["player_name", "stat_type", "line"],
    "summary": ["source", "book"],
}


def _older_than(ts: str, ref: str, hours: float) -> bool:
    from datetime import datetime
    try:
        a = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        b = datetime.fromisoformat(ref.replace("Z", "+00:00"))
    except ValueError:
        return False
    return (b - a).total_seconds() > hours * 3600


def source_for(path: Path) -> str:
    return path.parent.name if path.parent != DATA else path.stem


def newest_scraped_at(rows: list[dict]) -> str | None:
    vals = sorted(str(r.get("scraped_at") or "").strip() for r in rows if str(r.get("scraped_at") or "").strip())
    return vals[-1] if vals else None


def content_problem(source: str, rows: list[dict]) -> str | None:
    cols = CONTENT_COLUMNS.get(source, [])
    for col in cols:
        if rows and all(not str(r.get(col) or "").strip() for r in rows):
            return f"column '{col}' is blank in every saved row"
    return None


def build(status_path: Path = STATUS_PATH) -> dict:
    run_status = load_status(status_path).get("sources", {})
    files = {}
    for path in sorted(DATA.rglob("*.csv")):
        rel = str(path.relative_to(DATA.parent))
        source = source_for(path)
        _, rows = read_csv_rows(path)
        src = run_status.get(source, {})
        notes: list[str] = []
        problem = content_problem(source, rows)
        scraped = newest_scraped_at(rows)
        last_good = None if problem else scraped

        if not rows:
            status = "empty"
            notes.append("file has no data rows")
        elif problem:
            status = "error"
            notes.append(problem + "; saved data is not usable")
        else:
            status = "ok"

        sstat = src.get("status")
        if source in DERIVED_DIRS:
            # Derived file: ok when it has rows; report which inputs are not ok.
            not_ok = sorted(s for s, v in run_status.items() if v.get("status") != "ok")
            if not_ok:
                notes.append("built from saved snapshots; sources not ok on latest run: " + ", ".join(not_ok))
            files[rel] = {
                "source": source,
                "status": status,
                "rows": len(rows),
                "last_non_empty_update": newest_scraped_at(rows) if rows else None,
                "source_status": None,
                "source_checked_at": None,
                "source_last_success_at": None,
                "rows_fetched_last_run": None,
                "notes": notes,
            }
            continue
        if sstat == "off_season_empty":
            notes.append("latest fetch: source has no golf props right now (off-season); kept saved snapshot")
            if status == "ok":
                status = "off_season_empty"
        elif sstat == "error":
            notes.append("latest fetch failed; kept saved snapshot")
            if status == "ok":
                status = "error"
        elif sstat == "ok" and status == "ok":
            status = "ok"

        checked = src.get("checked_at")
        if source == "kalshi" and status == "ok" and scraped and checked and _older_than(scraped, checked, hours=6):
            status = "stale"
            notes.append("no open markets for this series on the latest fetch; saved snapshot kept")
        if status == "ok" and scraped and src.get("last_success_at") is None and sstat is None:
            notes.append("no fetcher status recorded yet")

        files[rel] = {
            "source": source,
            "status": status,
            "rows": len(rows),
            "last_non_empty_update": last_good,
            "source_status": sstat,
            "source_checked_at": src.get("checked_at"),
            "source_last_success_at": src.get("last_success_at"),
            "rows_fetched_last_run": src.get("rows_fetched"),
            "notes": notes + [n for n in src.get("notes", []) if n not in notes],
        }

    summary = {}
    for source in SOURCES:
        src = run_status.get(source)
        summary[source] = {
            "status": src.get("status") if src else "unknown",
            "checked_at": src.get("checked_at") if src else None,
            "last_success_at": src.get("last_success_at") if src else None,
            "rows_fetched": src.get("rows_fetched") if src else None,
            "notes": src.get("notes", []) if src else [],
        }

    return {
        "generated_at": utc_now_iso(),
        "note": (
            "status: ok = latest fetch returned rows; off_season_empty = source answered but has no golf props, "
            "saved snapshot kept; error = latest fetch failed or saved rows are unusable. "
            "last_non_empty_update = scraped_at stored in the file, null when saved rows are blank."
        ),
        "sources": summary,
        "files": files,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    payload = build()
    if args.dry_run:
        print(json.dumps(payload["sources"], indent=2))
        print("  dry-run: freshness.json not written")
    else:
        prev = None
        if OUT.exists():
            try:
                prev = json.loads(OUT.read_text(encoding="utf-8"))
            except ValueError:
                prev = None
        if prev is not None and props_common._stable(prev) == props_common._stable(payload):
            print(f"  {OUT.relative_to(DATA.parent)} unchanged")
        else:
            atomic_write_json(OUT, payload)
            print(f"  wrote {OUT.relative_to(DATA.parent)}")
    for source, s in payload["sources"].items():
        print(f"  {source}: {s['status']} (rows fetched: {s['rows_fetched']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
