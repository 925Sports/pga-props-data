#!/usr/bin/env python3
"""Fetch FanDuel Sportsbook golf odds from its public sportsbook API (no login).

Endpoint: https://sbapi.nj.sportsbook.fanduel.com/api/content-managed-page
          ?page=SPORT&eventTypeId=3   (eventTypeId 3 = Golf)
The "_ak" query value is the public application key the FanDuel website itself
sends from the browser; it is not a personal or paid API key.

The sport page lists the golf competitions currently offered (verified live
2026-12-27: "The Masters 2027" winner market with 88 runners, and "TGL 2027").
Competitions that have no markets on the sport page are fetched from
  /competition-page?competitionId=<id>&eventTypeId=3
(verified live: TGL 2027 season-winner market).

One row per runner (player / team) per market.

If FanDuel answers normally but lists no golf markets, the status is
off_season_empty and the saved CSV is kept.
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

HOSTS = [
    "https://sbapi.nj.sportsbook.fanduel.com/api",
    "https://sbapi.il.sportsbook.fanduel.com/api",
]
PUBLIC_APP_KEY = "FhMFpcPWXMeyZxOx"
GOLF_EVENT_TYPE = 3
OUTPUT = DATA / "fanduel" / "fanduel_golf.csv"

FIELDS = [
    "source", "competition", "event_id", "event_name", "market_id", "market_name", "market_type",
    "selection_id", "runner_name", "american_odds", "decimal_odds", "runner_status",
    "market_status", "start_time", "scraped_at",
]
REQUIRED = ["market_id", "runner_name", "american_odds"]


def _params(**extra):
    return {"_ak": PUBLIC_APP_KEY, "timezone": "America/Chicago", **extra}


def _check(payload, what: str) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("attachments"), dict):
        raise ValueError(f"unexpected FanDuel payload for {what}: no 'attachments'")
    return payload["attachments"]


def _american(runner: dict):
    odds = ((runner.get("winRunnerOdds") or {}).get("americanDisplayOdds") or {})
    v = odds.get("americanOddsInt", odds.get("americanOdds"))
    if v in (None, ""):
        return ""
    try:
        v = int(round(float(v)))
    except (TypeError, ValueError):
        return str(v)
    return f"+{v}" if v > 0 else str(v)


def _decimal(runner: dict):
    v = (((runner.get("winRunnerOdds") or {}).get("trueOdds") or {}).get("decimalOdds") or {}).get("decimalOdds")
    return "" if v in (None, "") else v


def parse_attachments(attachments: dict, scraped_at: str) -> list[dict]:
    competitions = attachments.get("competitions") or {}
    events = attachments.get("events") or {}
    rows = []
    for market in (attachments.get("markets") or {}).values():
        if not isinstance(market, dict):
            continue
        event = events.get(str(market.get("eventId"))) or {}
        comp = competitions.get(str(market.get("competitionId"))) or {}
        for runner in market.get("runners") or []:
            if not isinstance(runner, dict):
                continue
            rows.append({
                "source": "FanDuel",
                "competition": comp.get("name") or "",
                "event_id": market.get("eventId") or "",
                "event_name": event.get("name") or comp.get("name") or "",
                "market_id": market.get("marketId") or "",
                "market_name": market.get("marketName") or "",
                "market_type": market.get("marketType") or "",
                "selection_id": runner.get("selectionId") or "",
                "runner_name": (runner.get("runnerName") or "").strip(),
                "american_odds": _american(runner),
                "decimal_odds": _decimal(runner),
                "runner_status": runner.get("runnerStatus") or "",
                "market_status": market.get("marketStatus") or "",
                "start_time": market.get("marketTime") or event.get("openDate") or "",
                "scraped_at": scraped_at,
            })
    return rows


def competitions_without_markets(attachments: dict) -> list[str]:
    comps = attachments.get("competitions") or {}
    with_markets = {str(m.get("competitionId")) for m in (attachments.get("markets") or {}).values() if isinstance(m, dict)}
    return [str(cid) for cid in comps if str(cid) not in with_markets]


def fetch(client: HttpClient, scraped_at: str) -> tuple[list[dict], list[str]]:
    notes: list[str] = []
    host = None
    sport = None
    errors = []
    for h in HOSTS:
        try:
            sport = client.get_json(f"{h}/content-managed-page", params=_params(page="SPORT", eventTypeId=GOLF_EVENT_TYPE))
            host = h
            break
        except FetchError as exc:
            errors.append(f"{h}: {exc}")
    if host is None:
        raise FetchError("; ".join(errors)[:400])
    if host != HOSTS[0]:
        notes.append(f"primary host unavailable, used {host}")
    att = _check(sport, "golf sport page")
    rows = parse_attachments(att, scraped_at)
    for cid in competitions_without_markets(att):
        name = ((att.get("competitions") or {}).get(cid) or {}).get("name") or cid
        try:
            page = client.get_json(f"{host}/competition-page", params=_params(competitionId=cid, eventTypeId=GOLF_EVENT_TYPE))
            rows.extend(parse_attachments(_check(page, f"competition {cid}"), scraped_at))
        except FetchError as exc:
            if exc.status_code == 404:
                notes.append(f"{name}: no competition page (404)")
            else:
                notes.append(f"{name}: competition page failed: {str(exc)[:160]}")
        except ValueError as exc:
            notes.append(str(exc)[:160])
    # de-duplicate markets that appear on both pages
    seen, out = set(), []
    for r in rows:
        key = (str(r["market_id"]), str(r["selection_id"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out, notes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    print("Fetching FanDuel...")
    client = HttpClient(min_interval=0.8)
    rel = rel_path(OUTPUT)
    try:
        rows, notes = fetch(client, utc_now_iso())
    except (FetchError, ValueError) as exc:
        print(f"  FanDuel error: {exc}; keeping existing {OUTPUT.name}")
        record_status("fanduel", STATUS_ERROR, 0, [str(exc)[:300]], [rel], args.dry_run)
        return 0
    if not rows:
        note = "FanDuel answered normally but lists no golf markets right now"
        print(f"  FanDuel: {note}; keeping existing {OUTPUT.name}")
        record_status("fanduel", STATUS_OFF_SEASON, 0, [note] + notes, [rel], args.dry_run)
        return 0
    _, note = commit_rows(OUTPUT, rows, FIELDS, REQUIRED, args.dry_run)
    events = sorted({r["event_name"] for r in rows if r["event_name"]})
    print(f"  FanDuel: {note}; events: {', '.join(events)}")
    status = STATUS_ERROR if note.startswith("refused") else STATUS_OK
    record_status("fanduel", status, len(rows), [note, "events: " + ", ".join(events)] + notes, [rel], args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
