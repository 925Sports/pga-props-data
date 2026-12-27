#!/usr/bin/env python3
"""Fetch Polymarket golf prediction markets from the public Gamma API (no auth).

Endpoint: https://gamma-api.polymarket.com/events?tag_id=100219&closed=false
  tag_id 100219 is Polymarket's "Golf" tag and covers PGA TOUR, LIV, TGL and
  Ryder Cup events (verified live 2026-12-27: 10 open golf events).

One row per outcome:
  - Yes/No markets (futures, multi-candidate events): one row, outcome "Yes",
    selection = groupItemTitle (candidate) when present.
  - Two-way markets such as TGL matches (outcomes are the two teams): one row
    per team, with that team's price.

Prices are probabilities in dollars (0-1), like Kalshi. best_bid / best_ask are
for the first outcome (the "Yes" side, or outcome 0 of a two-way market); for
the second team of a two-way market they are flipped (1 - ask / 1 - bid).
outcome_price is Polymarket's displayed price and can sit far from the book
when the spread is wide, so best_bid / best_ask are the better quote.

An empty result (no open golf events) is off_season_empty and keeps the saved CSV.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from props_common import (  # noqa: E402
    rel_path,
    DATA, FetchError, HttpClient, STATUS_ERROR, STATUS_OFF_SEASON, STATUS_OK,
    commit_rows, record_status, utc_now_iso,
)

URL = "https://gamma-api.polymarket.com/events"
GOLF_TAG_ID = 100219
PAGE = 50
MAX_PAGES = 20
OUTPUT = DATA / "polymarket" / "polymarket_golf.csv"

FIELDS = [
    "source", "event_id", "event_slug", "event_title", "market_id", "question", "selection",
    "outcome", "outcome_price", "best_bid", "best_ask", "last_price", "spread",
    "volume", "liquidity", "end_date", "game_start_time", "status", "scraped_at",
]
REQUIRED = ["market_id", "question", "outcome"]


def _json_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except ValueError:
            return []
    return []


def _num(value):
    if value in (None, ""):
        return ""
    try:
        return float(value)
    except (TypeError, ValueError):
        return ""


def _flip(value):
    v = _num(value)
    return "" if v == "" else round(1.0 - v, 6)


def _fmt(value):
    if value == "" or value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.4f}".rstrip("0").rstrip(".") if value not in (0.0,) else "0"
    return str(value)


def market_rows(event: dict, market: dict, scraped_at: str) -> list[dict]:
    if market.get("closed") is True or market.get("active") is False:
        return []
    outcomes = [str(o) for o in _json_list(market.get("outcomes"))]
    prices = _json_list(market.get("outcomePrices"))
    base = {
        "source": "Polymarket",
        "event_id": event.get("id") or "",
        "event_slug": event.get("slug") or "",
        "event_title": (event.get("title") or "").strip(),
        "market_id": market.get("id") or "",
        "question": (market.get("question") or "").strip(),
        "selection": (market.get("groupItemTitle") or "").strip(),
        "spread": _fmt(_num(market.get("spread"))),
        "volume": _fmt(_num(market.get("volumeNum", market.get("volume")))),
        "liquidity": _fmt(_num(market.get("liquidityNum", market.get("liquidity")))),
        "end_date": market.get("endDate") or event.get("endDate") or "",
        "game_start_time": market.get("gameStartTime") or "",
        "status": "active" if market.get("active", True) else "",
        "scraped_at": scraped_at,
    }
    rows = []
    yes_no = [o.lower() for o in outcomes] == ["yes", "no"]
    if yes_no or len(outcomes) < 2:
        rows.append({
            **base,
            "outcome": outcomes[0] if outcomes else "Yes",
            "outcome_price": _fmt(_num(prices[0])) if prices else "",
            "best_bid": _fmt(_num(market.get("bestBid"))),
            "best_ask": _fmt(_num(market.get("bestAsk"))),
            "last_price": _fmt(_num(market.get("lastTradePrice"))),
        })
        return rows
    for i, outcome in enumerate(outcomes):
        price = _fmt(_num(prices[i])) if i < len(prices) else ""
        if i == 0:
            bid, ask, last = _fmt(_num(market.get("bestBid"))), _fmt(_num(market.get("bestAsk"))), _fmt(_num(market.get("lastTradePrice")))
        else:
            # bestBid/bestAsk/lastTradePrice quote outcome 0; flip for the other side.
            bid, ask = _fmt(_flip(market.get("bestAsk"))), _fmt(_flip(market.get("bestBid")))
            last = _fmt(_flip(market.get("lastTradePrice")))
        rows.append({
            **base,
            "selection": base["selection"] or outcome,
            "outcome": outcome,
            "outcome_price": price,
            "best_bid": bid,
            "best_ask": ask,
            "last_price": last,
        })
    return rows


def parse_events(events, scraped_at: str) -> list[dict]:
    if not isinstance(events, list):
        raise ValueError("unexpected Polymarket payload: expected a list of events")
    rows = []
    seen = set()
    for event in events:
        if not isinstance(event, dict) or event.get("closed") is True:
            continue
        for market in event.get("markets") or []:
            if not isinstance(market, dict):
                continue
            for row in market_rows(event, market, scraped_at):
                key = (row["market_id"], row["outcome"])
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
    return rows


def fetch_events(client: HttpClient) -> list[dict]:
    events: list[dict] = []
    for page in range(MAX_PAGES):
        data = client.get_json(URL, params={
            "tag_id": GOLF_TAG_ID, "closed": "false", "limit": PAGE, "offset": page * PAGE,
        })
        if not isinstance(data, list):
            raise FetchError("unexpected Polymarket payload: expected a list of events")
        events.extend(e for e in data if isinstance(e, dict))
        if len(data) < PAGE:
            break
    return events


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    print("Fetching Polymarket...")
    client = HttpClient(min_interval=0.5)
    rel = rel_path(OUTPUT)
    try:
        events = fetch_events(client)
        rows = parse_events(events, utc_now_iso())
    except (FetchError, ValueError) as exc:
        print(f"  Polymarket error: {exc}; keeping existing {OUTPUT.name}")
        record_status("polymarket", STATUS_ERROR, 0, [str(exc)[:300]], [rel], args.dry_run)
        return 0
    if not rows:
        note = f"Polymarket answered normally with {len(events)} open golf events but 0 open markets"
        print(f"  Polymarket: {note}; keeping existing {OUTPUT.name}")
        record_status("polymarket", STATUS_OFF_SEASON, 0, [note], [rel], args.dry_run)
        return 0
    _, note = commit_rows(OUTPUT, rows, FIELDS, REQUIRED, args.dry_run)
    n_events = len({r["event_id"] for r in rows})
    print(f"  Polymarket: {note} ({n_events} events)")
    status = STATUS_ERROR if note.startswith("refused") else STATUS_OK
    record_status("polymarket", status, len(rows), [note, f"open golf events: {n_events}"], [rel], args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
