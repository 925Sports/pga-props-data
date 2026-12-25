#!/usr/bin/env python3
"""Fetch PrizePicks golf projections.

Golf league IDs (verified against https://partner-api.prizepicks.com/leagues):
  1 PGA, 256 LPGA, 228 LIVGOLF, 131 EUROGOLF.

An HTTP 200 with an empty "data" list is a normal off-season slate, not an error.
Empty slates and failed requests never overwrite the last saved CSV, and never
stamp a new scraped_at onto stale rows.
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

URL = "https://partner-api.prizepicks.com/projections"
OUTPUT = DATA / "prizepicks" / "prizepicks_golf.csv"

GOLF_LEAGUES = [
    {"id": 1, "name": "PGA"},
    {"id": 256, "name": "LPGA"},
    {"id": 228, "name": "LIVGOLF"},
    {"id": 131, "name": "EUROGOLF"},
]

HEADERS = {
    "Referer": "https://app.prizepicks.com/",
    "Origin": "https://app.prizepicks.com",
}

FIELDS = [
    "source", "league", "player_id", "player_name", "position", "team", "stat_type",
    "line_score", "adjusted_odds", "odds_type", "status", "start_time", "data_id", "scraped_at",
]
REQUIRED = ["player_name", "stat_type", "line_score"]


def parse_league(data, league_name: str, scraped_at: str) -> list[dict]:
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ValueError(f"{league_name}: unexpected PrizePicks payload (no 'data' list)")
    included = data.get("included") or []
    player_map, team_map = {}, {}
    for item in included:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "new_player":
            player_map[str(item.get("id"))] = item.get("attributes") or {}
        elif item.get("type") == "team":
            team_map[str(item.get("id"))] = item.get("attributes") or {}

    rows = []
    for proj in data["data"]:
        attrs = proj.get("attributes") or {}
        rels = proj.get("relationships") or {}
        player_id = (((rels.get("new_player") or {}).get("data")) or {}).get("id")
        player = player_map.get(str(player_id), {})
        team = team_map.get(str(player.get("team_id")), {})
        rows.append({
            "source": "PrizePicks",
            "league": league_name,
            "player_id": player_id or "",
            "player_name": player.get("name") or attrs.get("name") or attrs.get("description") or "",
            "position": player.get("position") or "",
            "team": team.get("abbreviation") or team.get("team_name") or player.get("team_name") or player.get("team") or "",
            "stat_type": attrs.get("stat_type") or "",
            "line_score": attrs.get("line_score") if attrs.get("line_score") is not None else "",
            "adjusted_odds": attrs.get("adjusted_odds") if attrs.get("adjusted_odds") is not None else "",
            "odds_type": attrs.get("odds_type") or "",
            "status": attrs.get("status") or "",
            "start_time": attrs.get("start_time") or "",
            "data_id": proj.get("id") or "",
            "scraped_at": scraped_at,
        })
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    print("Fetching PrizePicks...")
    client = HttpClient(headers=HEADERS, min_interval=1.5, max_retries=4, backoff_base=3.0)
    scraped_at = utc_now_iso()
    rel = rel_path(OUTPUT)

    all_rows: list[dict] = []
    errors: list[str] = []
    empty: list[str] = []
    ok: list[str] = []
    for league in GOLF_LEAGUES:
        try:
            data = client.get_json(URL, params={"league_id": league["id"], "per_page": 1000, "single_stat": "true"})
            rows = parse_league(data, league["name"], scraped_at)
        except (FetchError, ValueError) as exc:
            errors.append(f"{league['name']}: {exc}")
            print(f"  {league['name']}: ERROR {str(exc)[:160]}")
            continue
        if rows:
            ok.append(f"{league['name']}={len(rows)}")
            all_rows.extend(rows)
        else:
            empty.append(league["name"])
        print(f"  {league['name']}: {len(rows)} projections")

    notes = []
    if ok:
        notes.append("leagues with props: " + ", ".join(ok))
    if empty:
        notes.append("empty slates: " + ", ".join(empty))
    notes.extend(errors)

    if all_rows:
        _, note = commit_rows(OUTPUT, all_rows, FIELDS, REQUIRED, args.dry_run)
        print(f"  PrizePicks: {note}")
        notes.append(note)
        if note.startswith("refused"):
            status = STATUS_ERROR
        elif errors:
            # Partial: wrote what we got, but flag that some leagues failed.
            status = STATUS_ERROR
        else:
            status = STATUS_OK
        record_status("prizepicks", status, len(all_rows), notes, [rel], args.dry_run)
        return 0

    if errors:
        print(f"  PrizePicks error: no rows and {len(errors)} league request(s) failed; keeping existing {OUTPUT.name}")
        record_status("prizepicks", STATUS_ERROR, 0, notes, [rel], args.dry_run)
    else:
        print(f"  PrizePicks: off-season, 0 golf projections on every league; keeping existing {OUTPUT.name}")
        record_status("prizepicks", STATUS_OFF_SEASON, 0, notes, [rel], args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
