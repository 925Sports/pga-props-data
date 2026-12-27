#!/usr/bin/env python3
"""Fetch Sleeper Picks golf player lines from Sleeper's public API (no auth).

Endpoints (verified live 2026-12-27):
  https://api.sleeper.app/lines/available   all active Picks lines, every sport
  https://api.sleeper.app/players/golf     golf player directory (id -> name)

On 2026-12-27 the board had ~3,500 lines across NBA, NFL, NHL, CFB and EPL and
no golf lines (off-season), while Sleeper does publish a golf player directory
and a 2027 golf schedule. Golf lines are picked out client-side by sport, so the
fetcher starts writing rows as soon as Sleeper posts golf lines.

Each line has options[] with outcome over/under, outcome_value (the line) and
payout_multiplier. One row per line.

No golf lines while the board is live = off_season_empty; saved CSV kept.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from props_common import (  # noqa: E402
    rel_path,
    DATA, FetchError, HttpClient, STATUS_ERROR, STATUS_OFF_SEASON, STATUS_OK,
    commit_rows, record_status, utc_now_iso,
)

LINES_URL = "https://api.sleeper.app/lines/available"
PLAYERS_URL = "https://api.sleeper.app/players/golf"
OUTPUT = DATA / "sleeper" / "sleeper_golf.csv"

FIELDS = [
    "source", "line_id", "player_id", "player_name", "stat_type", "line", "line_type",
    "over_multiplier", "under_multiplier", "sport", "game_id", "game_status",
    "line_status", "scraped_at",
]
REQUIRED = ["player_id", "player_name", "stat_type", "line"]


def is_golf(sport) -> bool:
    s = str(sport or "").lower()
    return s == "golf" or s.startswith("golf:") or s in {"pga", "lpga", "liv"}


def _option(options, outcome):
    for o in options or []:
        if isinstance(o, dict) and str(o.get("outcome", "")).lower() == outcome:
            return o
    return {}


def player_name(players: dict, pid: str) -> str:
    p = players.get(str(pid)) or {}
    meta = p.get("metadata") or {}
    name = meta.get("full_name") or " ".join(x for x in [p.get("first_name"), p.get("last_name")] if x)
    return (name or "").strip()


def parse_lines(lines, players: dict, scraped_at: str) -> list[dict]:
    if not isinstance(lines, list):
        raise ValueError("unexpected Sleeper payload: expected a list of lines")
    rows = []
    for ln in lines:
        if not isinstance(ln, dict) or not is_golf(ln.get("sport")):
            continue
        options = ln.get("options") or []
        over, under = _option(options, "over"), _option(options, "under")
        first = next((o for o in options if isinstance(o, dict)), {})
        pid = ln.get("subject_id") or first.get("subject_id") or ""
        line_val = over.get("outcome_value", under.get("outcome_value", first.get("outcome_value")))
        line_id = over.get("line_id") or under.get("line_id") or first.get("line_id") or ""
        rows.append({
            "source": "Sleeper",
            "line_id": line_id,
            "player_id": pid,
            "player_name": player_name(players, pid),
            "stat_type": str(ln.get("wager_type") or first.get("wager_type") or "").replace("_", " "),
            "line": "" if line_val is None else line_val,
            "line_type": ln.get("line_type") or "",
            "over_multiplier": over.get("payout_multiplier") or "",
            "under_multiplier": under.get("payout_multiplier") or "",
            "sport": ln.get("sport") or "",
            "game_id": ln.get("game_id") or "",
            "game_status": ln.get("game_status") or "",
            "line_status": ln.get("status") or "",
            "scraped_at": scraped_at,
        })
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    print("Fetching Sleeper...")
    client = HttpClient(min_interval=0.5)
    rel = rel_path(OUTPUT)
    try:
        lines = client.get_json(LINES_URL)
        if not isinstance(lines, list):
            raise FetchError("unexpected Sleeper payload: expected a list of lines")
        golf = [ln for ln in lines if isinstance(ln, dict) and is_golf(ln.get("sport"))]
        players = {}
        if golf:
            p = client.get_json(PLAYERS_URL)
            players = p if isinstance(p, dict) else {}
        rows = parse_lines(lines, players, utc_now_iso())
    except (FetchError, ValueError) as exc:
        print(f"  Sleeper error: {exc}; keeping existing {OUTPUT.name}")
        record_status("sleeper", STATUS_ERROR, 0, [str(exc)[:300]], [rel], args.dry_run)
        return 0

    if not lines:
        note = "Sleeper returned an empty board across all sports"
        print(f"  Sleeper error: {note}; keeping existing {OUTPUT.name}")
        record_status("sleeper", STATUS_ERROR, 0, [note], [rel], args.dry_run)
        return 0
    if not rows:
        note = f"Sleeper responded normally with {len(lines)} lines across all sports but 0 golf lines"
        print(f"  Sleeper: off-season / no golf lines; keeping existing {OUTPUT.name}")
        record_status("sleeper", STATUS_OFF_SEASON, 0, [note], [rel], args.dry_run)
        return 0

    _, note = commit_rows(OUTPUT, rows, FIELDS, REQUIRED, args.dry_run)
    print(f"  Sleeper: {note}")
    status = STATUS_ERROR if note.startswith("refused") else STATUS_OK
    record_status("sleeper", status, len(rows), [note], [rel], args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
