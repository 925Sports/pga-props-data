"""Tests for the additional prop sources: Polymarket, FanDuel, Data Golf multi-book odds, Sleeper, summary."""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ROOT / "scripts"))

import build_summary  # noqa: E402
import fetch_all  # noqa: E402
import fetch_fanduel  # noqa: E402
import fetch_polymarket  # noqa: E402
import fetch_sleeper  # noqa: E402
import fetch_sportsbooks  # noqa: E402
import props_common  # noqa: E402
import update_freshness  # noqa: E402
from props_common import FetchError, HttpClient  # noqa: E402

NOW = "2026-12-27T16:00:00Z"


def load(name):
    return json.loads((FIXTURES / name).read_text())


def text(name):
    return (FIXTURES / name).read_text()


def status_of(path: Path, source: str) -> dict:
    return json.loads(path.read_text())["sources"][source]


def isolate_status(monkeypatch, module, tmp_path) -> Path:
    status = tmp_path / "source_status.json"
    monkeypatch.setattr(module, "record_status", lambda *a, **k: props_common.record_status(*a, **{**k, "path": status}))
    return status


# ------------------------------------------------------------------ Polymarket

def test_polymarket_parses_live_golf_events():
    rows = fetch_polymarket.parse_events(load("polymarket_golf_events.json"), NOW)
    assert rows and all(set(r) == set(fetch_polymarket.FIELDS) for r in rows)
    ryder = [r for r in rows if r["event_slug"] == "2027-ryder-cup-winner"]
    assert {r["selection"] for r in ryder} == {"USA", "Europe", "Tie"}
    assert all(r["outcome"] == "Yes" for r in ryder)
    usa = next(r for r in ryder if r["selection"] == "USA")
    assert usa["outcome_price"] == "0.405"
    assert usa["best_bid"] == "0.28" and usa["best_ask"] == "0.53"


def test_polymarket_two_way_tgl_market_emits_one_row_per_team_with_flipped_book():
    rows = fetch_polymarket.parse_events(load("polymarket_golf_events.json"), NOW)
    tgl = [r for r in rows if r["event_slug"] == "tgl-jup-la-2026-12-27"]
    assert [r["outcome"] for r in tgl] == ["Jupiter Links Golf Club", "Los Angeles Golf Club"]
    first, second = tgl
    assert float(second["best_bid"]) == pytest.approx(1 - float(first["best_ask"]))
    assert float(second["best_ask"]) == pytest.approx(1 - float(first["best_bid"]))
    assert float(first["outcome_price"]) + float(second["outcome_price"]) == pytest.approx(1.0)


def test_polymarket_rejects_unexpected_shape():
    with pytest.raises(ValueError):
        fetch_polymarket.parse_events({"events": []}, NOW)


def test_polymarket_uses_golf_tag_and_pages():
    pages = [
        [{"id": str(i), "markets": []} for i in range(fetch_polymarket.PAGE)],
        [{"id": "last", "markets": []}],
    ]
    calls = []

    def fake(self, url, params=None):
        calls.append(dict(params))
        return pages.pop(0)

    client = HttpClient(session=type("S", (), {"headers": {}, "get": None})(), min_interval=0)
    client.get_json = fake.__get__(client)
    events = fetch_polymarket.fetch_events(client)
    assert len(events) == fetch_polymarket.PAGE + 1
    assert all(c["tag_id"] == 100219 and c["closed"] == "false" for c in calls)
    assert calls[1]["offset"] == fetch_polymarket.PAGE


def test_polymarket_writes_rows(tmp_path, monkeypatch):
    out = tmp_path / "polymarket_golf.csv"
    monkeypatch.setattr(fetch_polymarket, "OUTPUT", out)
    status = isolate_status(monkeypatch, fetch_polymarket, tmp_path)
    monkeypatch.setattr(fetch_polymarket, "fetch_events", lambda client: load("polymarket_golf_events.json"))
    fetch_polymarket.main([])
    rows = list(csv.DictReader(out.open()))
    assert len(rows) > 10
    assert status_of(status, "polymarket")["status"] == "ok"


def test_polymarket_empty_is_offseason_and_keeps_file(tmp_path, monkeypatch):
    out = tmp_path / "polymarket_golf.csv"
    original = "source,market_id,question\nPolymarket,1,Old\n"
    out.write_text(original)
    monkeypatch.setattr(fetch_polymarket, "OUTPUT", out)
    status = isolate_status(monkeypatch, fetch_polymarket, tmp_path)
    monkeypatch.setattr(fetch_polymarket, "fetch_events", lambda client: [])
    fetch_polymarket.main([])
    assert out.read_text() == original
    assert status_of(status, "polymarket")["status"] == "off_season_empty"


def test_polymarket_http_error_keeps_file(tmp_path, monkeypatch):
    out = tmp_path / "polymarket_golf.csv"
    out.write_text("source,market_id,question\nPolymarket,1,Old\n")
    monkeypatch.setattr(fetch_polymarket, "OUTPUT", out)
    status = isolate_status(monkeypatch, fetch_polymarket, tmp_path)

    def boom(client):
        raise FetchError("HTTP 503", 503)

    monkeypatch.setattr(fetch_polymarket, "fetch_events", boom)
    fetch_polymarket.main([])
    assert "Old" in out.read_text()
    assert status_of(status, "polymarket")["status"] == "error"


# ------------------------------------------------------------------ FanDuel

def test_fanduel_parses_live_masters_winner_market():
    att = load("fanduel_golf_sport.json")["attachments"]
    rows = fetch_fanduel.parse_attachments(att, NOW)
    assert len(rows) == 5
    row = rows[0]
    assert row["event_name"] == "The Masters 2027"
    assert row["competition"] == "The Masters 2027"
    assert row["market_name"] == "Winner"
    assert row["runner_name"] == "Scottie Scheffler"
    assert row["american_odds"] == "+380"
    assert row["decimal_odds"] == 4.8
    assert fetch_fanduel.competitions_without_markets(att) == ["12849810"]


def test_fanduel_parses_tgl_competition_page():
    rows = fetch_fanduel.parse_attachments(load("fanduel_tgl_competition.json")["attachments"], NOW)
    assert len(rows) == 7
    assert {r["event_name"] for r in rows} == {"TGL 2027"}
    assert rows[0]["runner_name"] == "Boston Common Golf"
    assert rows[0]["american_odds"] == "+410"


def test_fanduel_fetch_follows_competition_pages(monkeypatch):
    sport = load("fanduel_golf_sport.json")
    tgl = load("fanduel_tgl_competition.json")
    urls = []

    def fake(self, url, params=None):
        urls.append((url, dict(params or {})))
        return sport if url.endswith("/content-managed-page") else tgl

    monkeypatch.setattr(HttpClient, "get_json", fake)
    rows, notes = fetch_fanduel.fetch(HttpClient(min_interval=0), NOW)
    assert len(rows) == 12
    assert urls[0][1]["eventTypeId"] == 3
    assert urls[1][0].endswith("/competition-page") and urls[1][1]["competitionId"] == "12849810"
    assert notes == []


def test_fanduel_negative_odds_format():
    assert fetch_fanduel._american({"winRunnerOdds": {"americanDisplayOdds": {"americanOdds": -150}}}) == "-150"
    assert fetch_fanduel._american({}) == ""


def test_fanduel_empty_is_offseason_and_keeps_file(tmp_path, monkeypatch):
    out = tmp_path / "fanduel_golf.csv"
    original = "source,runner_name\nFanDuel,Someone\n"
    out.write_text(original)
    monkeypatch.setattr(fetch_fanduel, "OUTPUT", out)
    status = isolate_status(monkeypatch, fetch_fanduel, tmp_path)
    monkeypatch.setattr(fetch_fanduel, "fetch", lambda client, ts: ([], []))
    fetch_fanduel.main([])
    assert out.read_text() == original
    assert status_of(status, "fanduel")["status"] == "off_season_empty"


def test_fanduel_blocked_is_error_and_keeps_file(tmp_path, monkeypatch):
    out = tmp_path / "fanduel_golf.csv"
    out.write_text("source,runner_name\nFanDuel,Someone\n")
    monkeypatch.setattr(fetch_fanduel, "OUTPUT", out)
    status = isolate_status(monkeypatch, fetch_fanduel, tmp_path)

    def boom(client, ts):
        raise FetchError("HTTP 403 Access Denied", 403)

    monkeypatch.setattr(fetch_fanduel, "fetch", boom)
    fetch_fanduel.main([])
    assert "Someone" in out.read_text()
    assert status_of(status, "fanduel")["status"] == "error"


# ------------------------------------------------------------------ Data Golf multi-book

def test_dg_outrights_long_format_from_live_csv():
    rows = fetch_sportsbooks.parse_outrights(text("dg_outrights.csv"), NOW)
    assert rows and all(set(r) == set(fetch_sportsbooks.OUTRIGHT_FIELDS) for r in rows)
    scheffler = [r for r in rows if r["player_name"] == "Scottie Scheffler" and r["market"] == "win"]
    books = {r["book"]: r for r in scheffler}
    assert books["DraftKings"]["odds_american"] == "+148"
    assert books["FanDuel"]["odds_american"] == "+135"
    assert books["Data Golf baseline (history fit)"]["book_type"] == "model"
    assert all(r["event_name"] == "Hero World Challenge" for r in rows)
    assert all("," not in r["player_name"] for r in rows)


def test_dg_matchups_long_format_from_live_csv():
    rows = fetch_sportsbooks.parse_matchups(text("dg_matchups.csv"), NOW)
    assert rows
    books = {r["book"] for r in rows}
    assert {"DraftKings", "FanDuel", "Bet365", "Data Golf"} <= books
    dk = next(r for r in rows if r["book"] == "DraftKings")
    assert dk["p1_player_name"] == "Robert MacIntyre" and dk["p2_player_name"] == "Chris Gotterup"
    assert dk["p1_odds_american"] == "-104" and dk["p2_odds_american"] == "-122"
    # first fixture row has no DraftKings price, so no DraftKings row for the "separate bet" line
    assert not any(r["book"] == "DraftKings" and r["ties"] == "separate bet offered" for r in rows)


def test_dg_rejects_html_and_missing_columns():
    with pytest.raises(ValueError):
        fetch_sportsbooks.parse_outrights("<!DOCTYPE html><html>404</html>", NOW)
    with pytest.raises(ValueError):
        fetch_sportsbooks.parse_matchups("a,b\n1,2\n", NOW)


def test_dg_snapshot_age_note():
    rows = [{"last_updated": "2026-12-06 15:31:00 UTC", "event_name": "Hero World Challenge"}]
    note = fetch_sportsbooks.snapshot_age_note(rows, datetime(2026, 12, 27, tzinfo=timezone.utc))
    assert note and "Hero World Challenge" in note and "not live odds" in note
    assert fetch_sportsbooks.snapshot_age_note(rows, datetime(2026, 12, 7, tzinfo=timezone.utc)) is None


def _dg_main_setup(tmp_path, monkeypatch):
    outdir = tmp_path / "sportsbooks"
    monkeypatch.setattr(fetch_sportsbooks, "OUTRIGHTS_OUT", outdir / "dg_outrights_books.csv")
    monkeypatch.setattr(fetch_sportsbooks, "MATCHUPS_OUT", outdir / "dg_matchups_books.csv")
    return outdir, isolate_status(monkeypatch, fetch_sportsbooks, tmp_path)


def test_dg_main_writes_both_files(tmp_path, monkeypatch):
    outdir, status = _dg_main_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(HttpClient, "get_text", lambda self, url, params=None: text("dg_outrights.csv") if "outrights" in url else text("dg_matchups.csv"))
    fetch_sportsbooks.main([])
    assert (outdir / "dg_outrights_books.csv").exists()
    assert (outdir / "dg_matchups_books.csv").exists()
    assert status_of(status, "sportsbooks")["status"] == "ok"


def test_dg_main_failure_keeps_files(tmp_path, monkeypatch):
    outdir, status = _dg_main_setup(tmp_path, monkeypatch)
    outdir.mkdir()
    saved = outdir / "dg_outrights_books.csv"
    saved.write_text("source,book\nData Golf,DraftKings\n")

    def boom(self, url, params=None):
        raise FetchError("HTTP 404", 404)

    monkeypatch.setattr(HttpClient, "get_text", boom)
    fetch_sportsbooks.main([])
    assert "DraftKings" in saved.read_text()
    assert status_of(status, "sportsbooks")["status"] == "error"


def test_dg_main_empty_feed_is_offseason(tmp_path, monkeypatch):
    outdir, status = _dg_main_setup(tmp_path, monkeypatch)
    header_o = text("dg_outrights.csv").splitlines()[0] + "\n"
    header_m = text("dg_matchups.csv").splitlines()[0] + "\n"
    monkeypatch.setattr(HttpClient, "get_text", lambda self, url, params=None: header_o if "outrights" in url else header_m)
    fetch_sportsbooks.main([])
    assert not (outdir / "dg_outrights_books.csv").exists()
    assert status_of(status, "sportsbooks")["status"] == "off_season_empty"


def test_get_text_returns_csv_body():
    class Resp:
        status_code = 200
        text = "a,b\n1,2\n"
        headers = {}
        url = "https://example.test"

        def json(self):
            raise ValueError("not json")

    class Sess:
        headers = {}

        def get(self, url, params=None, timeout=None):
            return Resp()

    c = HttpClient(session=Sess(), min_interval=0)
    assert c.get_text("https://example.test") == "a,b\n1,2\n"
    with pytest.raises(FetchError):
        c.get_json("https://example.test")


# ------------------------------------------------------------------ Sleeper

def test_sleeper_live_board_has_no_golf_rows():
    rows = fetch_sleeper.parse_lines(load("sleeper_lines_live_no_golf.json"), {}, NOW)
    assert rows == []


def test_sleeper_parses_golf_line_with_player_name():
    players = load("sleeper_players_golf_sample.json")
    rows = fetch_sleeper.parse_lines(load("sleeper_lines_golf_shaped.json"), players, NOW)
    assert len(rows) == 1
    row = rows[0]
    assert row["player_name"] == "Scottie Scheffler"
    assert row["stat_type"] == "birdies"
    assert row["line"] == 0.5
    assert row["over_multiplier"] == "2.90" and row["under_multiplier"] == "1.25"


def test_sleeper_rejects_unexpected_shape():
    with pytest.raises(ValueError):
        fetch_sleeper.parse_lines({"lines": []}, {}, NOW)


def test_sleeper_offseason_keeps_existing(tmp_path, monkeypatch):
    out = tmp_path / "sleeper_golf.csv"
    monkeypatch.setattr(fetch_sleeper, "OUTPUT", out)
    status = isolate_status(monkeypatch, fetch_sleeper, tmp_path)
    monkeypatch.setattr(HttpClient, "get_json", lambda self, url, params=None: load("sleeper_lines_live_no_golf.json"))
    fetch_sleeper.main([])
    assert not out.exists()
    entry = status_of(status, "sleeper")
    assert entry["status"] == "off_season_empty"
    assert "0 golf lines" in entry["notes"][0]


def test_sleeper_writes_golf_rows(tmp_path, monkeypatch):
    out = tmp_path / "sleeper_golf.csv"
    monkeypatch.setattr(fetch_sleeper, "OUTPUT", out)
    status = isolate_status(monkeypatch, fetch_sleeper, tmp_path)
    payloads = {
        fetch_sleeper.LINES_URL: load("sleeper_lines_golf_shaped.json"),
        fetch_sleeper.PLAYERS_URL: load("sleeper_players_golf_sample.json"),
    }
    monkeypatch.setattr(HttpClient, "get_json", lambda self, url, params=None: payloads[url])
    fetch_sleeper.main([])
    rows = list(csv.DictReader(out.open()))
    assert rows[0]["player_name"] == "Scottie Scheffler"
    assert status_of(status, "sleeper")["status"] == "ok"


def test_sleeper_error_status(tmp_path, monkeypatch):
    out = tmp_path / "sleeper_golf.csv"
    out.write_text("source,player_name\nSleeper,Someone\n")
    monkeypatch.setattr(fetch_sleeper, "OUTPUT", out)
    status = isolate_status(monkeypatch, fetch_sleeper, tmp_path)

    def boom(self, url, params=None):
        raise FetchError("HTTP 500", 500)

    monkeypatch.setattr(HttpClient, "get_json", boom)
    fetch_sleeper.main([])
    assert "Someone" in out.read_text()
    assert status_of(status, "sleeper")["status"] == "error"


# ------------------------------------------------------------------ summary + wiring

def test_american_to_prob():
    assert build_summary.american_to_prob("+400") == "0.2000"
    assert build_summary.american_to_prob("-200") == "0.6667"
    assert build_summary.american_to_prob("") == ""


def test_summary_combines_sources(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "polymarket").mkdir(parents=True)
    (data / "fanduel").mkdir()
    (data / "kalshi").mkdir()
    poly = fetch_polymarket.parse_events(load("polymarket_golf_events.json"), NOW)
    props_common.atomic_write_csv(data / "polymarket" / "polymarket_golf.csv", poly, fetch_polymarket.FIELDS)
    fd = fetch_fanduel.parse_attachments(load("fanduel_golf_sport.json")["attachments"], NOW)
    props_common.atomic_write_csv(data / "fanduel" / "fanduel_golf.csv", fd, fetch_fanduel.FIELDS)
    (data / "kalshi" / "all_kalshi.csv").write_text(
        "source,series,ticker,event_ticker,title,yes_bid,yes_ask,last_price,scraped_at\n"
        "Kalshi,KXPGATOUR,T,KXPGATOUR-MAST27,Masters Tournament: Jordan Spieth wins,0.0100,0.0120,0.0110,t\n"
    )
    monkeypatch.setattr(build_summary, "DATA", data)
    rows = build_summary.build()
    sources = {r["source"] for r in rows}
    assert sources == {"Polymarket", "FanDuel", "Kalshi"}
    kalshi = next(r for r in rows if r["source"] == "Kalshi")
    assert kalshi["price_prob"] == "0.0110"
    scheff = next(r for r in rows if r["source"] == "FanDuel")
    assert scheff["odds_american"] == "+380" and scheff["price_prob"] == "0.2083"
    ranges = [r for r in rows if r["event_name"] == "Scottie Scheffler 2027 PGA TOUR Wins"]
    assert ranges and all(r["player_name"] == "" for r in ranges)
    build_summary.main([])
    written = list(csv.DictReader((data / "summary" / "all_books_summary.csv").open()))
    assert len(written) == len(rows)
    assert list(written[0]) == build_summary.FIELDS


def test_fetch_all_runs_new_sources():
    import inspect
    src = inspect.getsource(fetch_all.main)
    for name in ("fetch_polymarket.main", "fetch_fanduel.main", "fetch_sportsbooks.main", "fetch_sleeper.main", "build_summary.main"):
        assert name in src


def test_freshness_reports_new_sources_and_summary(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "polymarket").mkdir(parents=True)
    (data / "summary").mkdir()
    (data / "sleeper").mkdir()
    (data / "polymarket" / "polymarket_golf.csv").write_text(
        "source,market_id,question,scraped_at\nPolymarket,1,Q,2026-12-27T16:00:00Z\n")
    (data / "summary" / "all_books_summary.csv").write_text(
        "source,book,scraped_at\nPolymarket,Polymarket,2026-12-27T16:00:00Z\n")
    (data / "sleeper" / "sleeper_golf.csv").write_text(
        "source,player_name,stat_type,line,scraped_at\nSleeper,Scottie Scheffler,birdies,3.5,2026-12-20T00:00:00Z\n")
    status = data / "source_status.json"
    status.write_text(json.dumps({"sources": {
        "polymarket": {"status": "ok", "checked_at": NOW, "rows_fetched": 1, "notes": []},
        "sleeper": {"status": "off_season_empty", "checked_at": NOW, "rows_fetched": 0, "notes": []},
    }}))
    monkeypatch.setattr(update_freshness, "DATA", data)
    payload = update_freshness.build(status)
    assert payload["files"]["data/polymarket/polymarket_golf.csv"]["status"] == "ok"
    assert payload["files"]["data/sleeper/sleeper_golf.csv"]["status"] == "off_season_empty"
    summary = payload["files"]["data/summary/all_books_summary.csv"]
    assert summary["status"] == "ok"
    assert summary["last_non_empty_update"] == "2026-12-27T16:00:00Z"
    assert "sleeper" in payload["sources"] and "fanduel" in payload["sources"]
