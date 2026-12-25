#!/usr/bin/env python3
"""Fetch Underdog golf over/under lines.

Underdog retired the old beta endpoints: /beta/v3/over_under_lines (and v4-v6) now
answer HTTP 426 "Upgrade Required". The public /v1/over_under_lines endpoint works
and returns a normalized payload:
  over_under_lines[] -> stat_value, options[] (choice higher/lower, american_price),
                        over_under.appearance_stat.appearance_id / display_stat
  appearances[]      -> player_id, match_id
  players[]          -> first_name, last_name, sport_id
  games[] / solo_games[] -> title, sport_id, scheduled_at

The previous parser looked for flat top-level keys (player_id, stat, line), so even
when requests succeeded every column except id was blank.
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

URL = "https://api.underdogfantasy.com/v1/over_under_lines"
OUTPUT = DATA / "underdog" / "underdog_lines.csv"

GOLF_SPORTS = {"PGA", "LPGA", "LIV", "LIVGOLF", "DPWT", "DPW", "EUROGOLF", "KFT", "KORN", "GOLF", "PGATOUR", "CHAMP", "TGL"}

FIELDS = [
    "source", "id", "player_id", "player_name", "stat_type", "line",
    "over_odds", "under_odds", "sport_id", "match_title", "scheduled_at",
    "line_status", "scraped_at",
]
REQUIRED = ["id", "player_name", "stat_type", "line"]


def _index(items, key="id"):
    return {str(i.get(key)): i for i in items or [] if isinstance(i, dict) and i.get(key) is not None}


def _price(options, choices):
    for opt in options or []:
        if not isinstance(opt, dict):
            continue
        if str(opt.get("choice", "")).lower() in choices:
            return opt.get("american_price") or ((opt.get("odds") or {}).get("fantasy") or {}).get("american") or ""
    return ""


def parse_underdog(payload, golf_only: bool = True, scraped_at: str | None = None) -> list[dict]:
    """Flatten the v1 payload into rows. Raises ValueError on an unexpected shape."""
    if not isinstance(payload, dict) or "over_under_lines" not in payload:
        raise ValueError("unexpected Underdog payload: missing 'over_under_lines'")
    lines = payload.get("over_under_lines") or []
    appearances = _index(payload.get("appearances"))
    players = _index(payload.get("players"))
    matches = _index((payload.get("games") or []) + (payload.get("solo_games") or []))
    scraped_at = scraped_at or utc_now_iso()

    rows = []
    for line in lines:
        if not isinstance(line, dict):
            continue
        ou = line.get("over_under") or {}
        app_stat = ou.get("appearance_stat") or {}
        appearance = appearances.get(str(app_stat.get("appearance_id")), {})
        player = players.get(str(appearance.get("player_id")), {})
        match = matches.get(str(app_stat.get("match_id") or appearance.get("match_id")), {})
        sport = player.get("sport_id") or match.get("sport_id") or ""
        if golf_only and str(sport).upper() not in GOLF_SPORTS:
            continue
        name = " ".join(p for p in [player.get("first_name"), player.get("last_name")] if p).strip()
        options = line.get("options") or []
        rows.append({
            "source": "Underdog",
            "id": line.get("id"),
            "player_id": appearance.get("player_id") or player.get("id") or "",
            "player_name": name,
            "stat_type": app_stat.get("display_stat") or app_stat.get("stat") or "",
            "line": line.get("stat_value") or "",
            "over_odds": _price(options, {"higher", "over"}),
            "under_odds": _price(options, {"lower", "under"}),
            "sport_id": sport,
            "match_title": match.get("title") or "",
            "scheduled_at": match.get("scheduled_at") or "",
            "line_status": line.get("status") or "",
            "scraped_at": scraped_at,
        })
    return rows


def fetch(client: HttpClient) -> tuple[list[dict], int]:
    """Return (golf rows, total lines on the board across all sports)."""
    payload = client.get_json(URL)
    if not isinstance(payload, dict) or "over_under_lines" not in payload:
        raise FetchError("unexpected Underdog payload: missing 'over_under_lines'")
    total = len(payload.get("over_under_lines") or [])
    rows = parse_underdog(payload, golf_only=True)
    if not rows:
        # Golf may be served only via solo_games or a sport filter; double-check each golf sport.
        for sport in ("PGA", "LPGA", "LIV"):
            sub = client.get_json(URL, params={"sport_id": sport})
            rows.extend(parse_underdog(sub, golf_only=True))
    return rows, total


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="fetch and validate but do not write files")
    args = ap.parse_args(argv)
    print("Fetching Underdog...")
    client = HttpClient(min_interval=0.5)
    notes: list[str] = []
    try:
        rows, total = fetch(client)
    except (FetchError, ValueError) as exc:
        notes.append(str(exc))
        print(f"  Underdog error: {exc}; keeping existing {OUTPUT.name}")
        record_status("underdog", STATUS_ERROR, 0, notes, [rel_path(OUTPUT)], args.dry_run)
        return 0

    if not rows:
        notes.append(f"Underdog responded normally with {total} lines across all sports but 0 golf lines")
        print(f"  Underdog: off-season / no golf lines ({total} non-golf lines on the board); keeping existing {OUTPUT.name}")
        record_status("underdog", STATUS_OFF_SEASON, 0, notes, [rel_path(OUTPUT)], args.dry_run)
        return 0

    written, note = commit_rows(OUTPUT, rows, FIELDS, REQUIRED, args.dry_run)
    print(f"  Underdog: {note}")
    if note.startswith("refused"):
        record_status("underdog", STATUS_ERROR, len(rows), [note], [rel_path(OUTPUT)], args.dry_run)
        return 0
    notes.append(note)
    record_status("underdog", STATUS_OK, len(rows), notes, [rel_path(OUTPUT)], args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
