#!/usr/bin/env python3
"""Build data/summary/all_books_summary.csv: one normalized table across every source.

Long format, one row per quoted outcome / side:
  source          Underdog | PrizePicks | Sleeper | Kalshi | Polymarket | FanDuel | Data Golf
  book            the sportsbook / app that posted the price (Data Golf rows carry the book name)
  market_type     player_prop | outright | matchup | prediction_market
  event_name      tournament / event / match title when known
  market          stat type or market name (Round Strokes, win, top_10, Winner, ...)
  player_name     golfer (or candidate / team) the row is about
  opponent        other golfer for matchups
  selection       Over / Under / Yes / <team> / player
  line            prop line when applicable
  odds_american   American odds when the source quotes odds
  price_prob      implied probability 0-1 (prediction-market price, or converted odds)
  source_updated_at  when the upstream source says the price was updated (falls back to scraped_at)
  scraped_at      when this repo saved the source file
  source_file     which CSV the row came from

Each source file keeps its own snapshot rules, so a source that is off-season
contributes its last saved snapshot; source_updated_at shows how old it is.
Existing per-source CSV filenames and columns are not changed.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from props_common import DATA, atomic_write_csv, read_csv_rows, rel_path  # noqa: E402

def out_path() -> Path:
    return DATA / "summary" / "all_books_summary.csv"

FIELDS = [
    "source", "book", "market_type", "event_name", "market", "player_name", "opponent",
    "selection", "line", "odds_american", "price_prob", "source_updated_at", "scraped_at",
    "source_file",
]


def american_to_prob(odds) -> str:
    s = str(odds or "").strip().replace(",", "")
    if not s:
        return ""
    try:
        v = float(s)
    except ValueError:
        return ""
    if v == 0:
        return ""
    p = 100.0 / (v + 100.0) if v > 0 else (-v) / (-v + 100.0)
    return f"{p:.4f}"


def _rows(rel: str) -> list[dict]:
    return read_csv_rows(DATA / rel)[1]


def _newest(rows: list[dict]) -> str:
    vals = sorted(str(r.get("scraped_at") or "") for r in rows if r.get("scraped_at"))
    return vals[-1] if vals else ""


def from_underdog() -> list[dict]:
    rel = "underdog/underdog_lines.csv"
    out = []
    for r in _rows(rel):
        if not (r.get("player_name") or "").strip():
            continue  # legacy blank rows
        for side, col in (("Over", "over_odds"), ("Under", "under_odds")):
            odds = r.get(col) or ""
            if side == "Under" and not odds:
                continue
            out.append({
                "source": "Underdog", "book": "Underdog", "market_type": "player_prop",
                "event_name": r.get("match_title") or "", "market": r.get("stat_type") or "",
                "player_name": r.get("player_name") or "", "opponent": "", "selection": side,
                "line": r.get("line") or "", "odds_american": odds, "price_prob": american_to_prob(odds),
                "source_updated_at": r.get("scraped_at") or "", "scraped_at": r.get("scraped_at") or "",
                "source_file": f"data/{rel}",
            })
    return out


def from_prizepicks() -> list[dict]:
    rel = "prizepicks/prizepicks_golf.csv"
    out = []
    for r in _rows(rel):
        if not (r.get("player_name") or "").strip():
            continue
        out.append({
            "source": "PrizePicks", "book": "PrizePicks", "market_type": "player_prop",
            "event_name": r.get("league") or "", "market": r.get("stat_type") or "",
            "player_name": r.get("player_name") or "", "opponent": "", "selection": "Over/Under",
            "line": r.get("line_score") or "", "odds_american": "", "price_prob": "",
            "source_updated_at": r.get("scraped_at") or "", "scraped_at": r.get("scraped_at") or "",
            "source_file": f"data/{rel}",
        })
    return out


def from_sleeper() -> list[dict]:
    rel = "sleeper/sleeper_golf.csv"
    out = []
    for r in _rows(rel):
        for side, col in (("Over", "over_multiplier"), ("Under", "under_multiplier")):
            mult = (r.get(col) or "").strip()
            if side == "Under" and not mult:
                continue
            prob = ""
            try:
                prob = f"{1.0 / float(mult):.4f}" if float(mult) > 0 else ""
            except ValueError:
                prob = ""
            out.append({
                "source": "Sleeper", "book": "Sleeper", "market_type": "player_prop",
                "event_name": "", "market": r.get("stat_type") or "",
                "player_name": r.get("player_name") or "", "opponent": "", "selection": side,
                "line": r.get("line") or "", "odds_american": "", "price_prob": prob,
                "source_updated_at": r.get("scraped_at") or "", "scraped_at": r.get("scraped_at") or "",
                "source_file": f"data/{rel}",
            })
    return out


def from_kalshi() -> list[dict]:
    rel = "kalshi/all_kalshi.csv"
    out = []
    for r in _rows(rel):
        bid, ask = r.get("yes_bid") or "", r.get("yes_ask") or ""
        mid = ""
        try:
            if bid != "" and ask != "":
                mid = f"{(float(bid) + float(ask)) / 2:.4f}"
        except ValueError:
            mid = ""
        price = mid or (r.get("last_price") or "")
        out.append({
            "source": "Kalshi", "book": "Kalshi", "market_type": "prediction_market",
            "event_name": r.get("event_ticker") or "", "market": r.get("series") or "",
            "player_name": "", "opponent": "", "selection": r.get("title") or "",
            "line": "", "odds_american": "", "price_prob": price,
            "source_updated_at": r.get("scraped_at") or "", "scraped_at": r.get("scraped_at") or "",
            "source_file": f"data/{rel}",
        })
    return out


def _poly_price(r: dict) -> str:
    bid, ask = (r.get("best_bid") or "").strip(), (r.get("best_ask") or "").strip()
    try:
        b = float(bid) if bid else None
        a = float(ask) if ask else None
    except ValueError:
        b = a = None
    # Use the bid/ask midpoint only when the book is reasonably tight; wide
    # off-season books make the midpoint meaningless, so fall back to the
    # displayed outcome price.
    if b is not None and a is not None and (a - b) <= 0.2:
        return f"{(a + b) / 2:.4f}"
    return r.get("outcome_price") or r.get("last_price") or ""


def from_polymarket() -> list[dict]:
    rel = "polymarket/polymarket_golf.csv"
    out = []
    for r in _rows(rel):
        selection = r.get("selection") or ""
        outcome = r.get("outcome") or ""
        if outcome.lower() in ("yes", "no"):
            label = f"{selection} ({outcome})" if selection else outcome
            # Range buckets ("2-3") are outcomes, not golfers.
            player = "" if selection and not any(ch.isalpha() for ch in selection) else selection
        else:
            label = outcome or selection
            player = selection or outcome
        out.append({
            "source": "Polymarket", "book": "Polymarket", "market_type": "prediction_market",
            "event_name": r.get("event_title") or "", "market": r.get("question") or "",
            "player_name": player, "opponent": "", "selection": label,
            "line": "", "odds_american": "", "price_prob": _poly_price(r),
            "source_updated_at": r.get("scraped_at") or "", "scraped_at": r.get("scraped_at") or "",
            "source_file": f"data/{rel}",
        })
    return out


def from_fanduel() -> list[dict]:
    rel = "fanduel/fanduel_golf.csv"
    out = []
    for r in _rows(rel):
        odds = r.get("american_odds") or ""
        out.append({
            "source": "FanDuel", "book": "FanDuel", "market_type": "outright",
            "event_name": r.get("event_name") or r.get("competition") or "",
            "market": r.get("market_name") or "", "player_name": r.get("runner_name") or "",
            "opponent": "", "selection": r.get("runner_name") or "", "line": "",
            "odds_american": odds, "price_prob": american_to_prob(odds),
            "source_updated_at": r.get("scraped_at") or "", "scraped_at": r.get("scraped_at") or "",
            "source_file": f"data/{rel}",
        })
    return out


def from_dg_outrights() -> list[dict]:
    rel = "sportsbooks/dg_outrights_books.csv"
    out = []
    for r in _rows(rel):
        odds = r.get("odds_american") or ""
        book = r.get("book") or ""
        out.append({
            "source": "Data Golf", "book": book, "market_type": "outright",
            "event_name": r.get("event_name") or "", "market": r.get("market") or "",
            "player_name": r.get("player_name") or "", "opponent": "",
            "selection": r.get("player_name") or "", "line": "",
            "odds_american": odds, "price_prob": american_to_prob(odds),
            "source_updated_at": r.get("last_updated") or r.get("scraped_at") or "",
            "scraped_at": r.get("scraped_at") or "", "source_file": f"data/{rel}",
        })
    return out


def from_dg_matchups() -> list[dict]:
    rel = "sportsbooks/dg_matchups_books.csv"
    out = []
    for r in _rows(rel):
        for side, opp, col in (
            (r.get("p1_player_name") or "", r.get("p2_player_name") or "", "p1_odds_american"),
            (r.get("p2_player_name") or "", r.get("p1_player_name") or "", "p2_odds_american"),
        ):
            odds = r.get(col) or ""
            if not odds:
                continue
            out.append({
                "source": "Data Golf", "book": r.get("book") or "", "market_type": "matchup",
                "event_name": r.get("event_name") or "", "market": r.get("market") or "",
                "player_name": side, "opponent": opp, "selection": side, "line": "",
                "odds_american": odds, "price_prob": american_to_prob(odds),
                "source_updated_at": r.get("last_updated") or r.get("scraped_at") or "",
                "scraped_at": r.get("scraped_at") or "", "source_file": f"data/{rel}",
            })
    return out


BUILDERS = [
    from_underdog, from_prizepicks, from_sleeper, from_kalshi, from_polymarket,
    from_fanduel, from_dg_outrights, from_dg_matchups,
]


def build() -> list[dict]:
    rows: list[dict] = []
    for fn in BUILDERS:
        rows.extend(fn())
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    rows = build()
    if not rows:
        print("  all_books_summary.csv: no source rows; kept existing file")
        return 0
    if args.dry_run:
        print(f"  dry-run: would write {len(rows)} rows to all_books_summary.csv")
        return 0
    _, old = read_csv_rows(out_path())
    if old == [{k: str(r.get(k, "")) for k in FIELDS} for r in rows]:
        print(f"  all_books_summary.csv unchanged ({len(rows)} rows)")
        return 0
    atomic_write_csv(out_path(), rows, FIELDS)
    by_source: dict[str, int] = {}
    for r in rows:
        by_source[r["source"]] = by_source.get(r["source"], 0) + 1
    print(f"  wrote {len(rows)} rows -> {rel_path(out_path())} " +
          ", ".join(f"{k}={v}" for k, v in sorted(by_source.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
