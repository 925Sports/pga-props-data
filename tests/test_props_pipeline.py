"""Unit tests for the props pipeline reliability fixes."""
from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_kalshi  # noqa: E402
import fetch_prizepicks  # noqa: E402
import fetch_underdog  # noqa: E402
import props_common  # noqa: E402
import update_freshness  # noqa: E402
from props_common import FetchError, HttpClient, commit_rows, read_csv_rows, validate_rows  # noqa: E402


class FakeResponse:
    def __init__(self, status_code, payload=None, text="", headers=None, url="https://example.test"):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text else (json.dumps(payload) if payload is not None else "")
        self.headers = headers or {}
        self.url = url

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def client_with(responses, **kw):
    sleeps = []
    c = HttpClient(session=FakeSession(responses), min_interval=0, sleep=sleeps.append, rng=lambda: 1.0, **kw)
    return c, sleeps


# ------------------------------------------------------------------ Underdog

def underdog_payload():
    return {
        "appearances": [
            {"id": "app-golf", "player_id": "p-golf", "match_id": 1},
            {"id": "app-nfl", "player_id": "p-nfl", "match_id": 2},
        ],
        "players": [
            {"id": "p-golf", "first_name": "Scottie", "last_name": "Scheffler", "sport_id": "PGA"},
            {"id": "p-nfl", "first_name": "Nik", "last_name": "Bonitto", "sport_id": "NFL"},
        ],
        "games": [],
        "solo_games": [
            {"id": 1, "title": "The American Express R1", "sport_id": "PGA", "scheduled_at": "2027-01-21T16:00:00Z"},
        ],
        "over_under_lines": [
            {
                "id": "line-golf",
                "stat_value": "68.5",
                "status": "active",
                "over_under": {"appearance_stat": {"appearance_id": "app-golf", "match_id": 1, "display_stat": "Round Strokes", "stat": "round_strokes"}},
                "options": [
                    {"choice": "higher", "american_price": "-115"},
                    {"choice": "lower", "american_price": "-110"},
                ],
            },
            {
                "id": "line-nfl",
                "stat_value": "0.25",
                "over_under": {"appearance_stat": {"appearance_id": "app-nfl", "match_id": 2, "display_stat": "Sacks"}},
                "options": [{"choice": "higher", "american_price": "+107"}],
            },
        ],
    }


def test_underdog_parses_nested_v1_fields_and_filters_golf():
    rows = fetch_underdog.parse_underdog(underdog_payload(), scraped_at="2026-12-25T00:00:00Z")
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == "line-golf"
    assert row["player_id"] == "p-golf"
    assert row["player_name"] == "Scottie Scheffler"
    assert row["stat_type"] == "Round Strokes"
    assert row["line"] == "68.5"
    assert row["over_odds"] == "-115"
    assert row["under_odds"] == "-110"
    assert row["sport_id"] == "PGA"
    assert row["match_title"] == "The American Express R1"


def test_underdog_rejects_unexpected_shape():
    with pytest.raises(ValueError):
        fetch_underdog.parse_underdog({"data": []})


def test_underdog_uses_v1_endpoint():
    assert fetch_underdog.URL == "https://api.underdogfantasy.com/v1/over_under_lines"
    assert "/beta/" not in fetch_underdog.URL


def test_underdog_426_is_error_and_keeps_file(tmp_path, monkeypatch):
    out = tmp_path / "underdog_lines.csv"
    out.write_text("source,id\nUnderdog,abc\n")
    status = tmp_path / "source_status.json"
    monkeypatch.setattr(fetch_underdog, "OUTPUT", out)
    monkeypatch.setattr(props_common, "STATUS_PATH", status)
    monkeypatch.setattr(fetch_underdog, "record_status", lambda *a, **k: props_common.record_status(*a, **{**k, "path": status}))

    def boom(self, url, params=None):
        raise FetchError("HTTP 426 from underdog: Upgrade Required", 426)

    monkeypatch.setattr(HttpClient, "get_json", boom)
    assert fetch_underdog.main([]) == 0
    assert out.read_text() == "source,id\nUnderdog,abc\n"
    saved = json.loads(status.read_text())["sources"]["underdog"]
    assert saved["status"] == "error"
    assert saved["last_success_at"] is None


def test_underdog_offseason_keeps_existing(tmp_path, monkeypatch):
    out = tmp_path / "underdog_lines.csv"
    out.write_text("source,id,player_name\nUnderdog,abc,Someone\n")
    status = tmp_path / "source_status.json"
    monkeypatch.setattr(fetch_underdog, "OUTPUT", out)
    monkeypatch.setattr(fetch_underdog, "record_status", lambda *a, **k: props_common.record_status(*a, **{**k, "path": status}))
    payload = underdog_payload()
    for pl in payload["players"]:
        pl["sport_id"] = "NFL"  # board is live, but no golf
    monkeypatch.setattr(HttpClient, "get_json", lambda self, url, params=None: payload if params is None else {"over_under_lines": [], "appearances": [], "players": []})
    fetch_underdog.main([])
    assert "Someone" in out.read_text()
    assert json.loads(status.read_text())["sources"]["underdog"]["status"] == "off_season_empty"


# ------------------------------------------------------------------ Kalshi

def test_kalshi_follows_cursor_within_series():
    pages = [
        FakeResponse(200, {"markets": [{"ticker": "A"}], "cursor": "c1"}),
        FakeResponse(200, {"markets": [{"ticker": "B"}], "cursor": ""}),
    ]
    c, _ = client_with(pages)
    markets = fetch_kalshi.fetch_series(c, "https://kalshi.test", "KXPGATOUR")
    assert [m["ticker"] for m in markets] == ["A", "B"]
    calls = c.session.calls
    assert all(params["series_ticker"] == "KXPGATOUR" for _, params in calls)
    assert calls[1][1]["cursor"] == "c1"


def test_kalshi_429_backoff_honors_retry_after_then_succeeds():
    responses = [
        FakeResponse(429, text="too many requests", headers={"Retry-After": "7"}),
        FakeResponse(429, text="too many requests"),
        FakeResponse(200, {"markets": [], "cursor": ""}),
    ]
    c, sleeps = client_with(responses, max_retries=4, backoff_base=1.0, max_backoff=30)
    data = c.get_json("https://kalshi.test/markets", params={"series_ticker": "KXPGAH2H"})
    assert data["markets"] == []
    assert c.retries == 2
    assert sleeps[0] >= 7  # Retry-After respected
    assert sleeps[1] > sleeps[0] or sleeps[1] >= 2  # exponential growth


def test_kalshi_429_exhausted_raises_fetch_error():
    c, _ = client_with([FakeResponse(429, text="slow down")] * 3, max_retries=2)
    with pytest.raises(FetchError) as ei:
        c.get_json("https://kalshi.test/markets")
    assert ei.value.status_code == 429


def test_kalshi_queries_only_series_and_keeps_files_on_empty(tmp_path, monkeypatch):
    outdir = tmp_path / "kalshi"
    outdir.mkdir()
    existing = outdir / "kxpgatop5.csv"
    existing.write_text("source,series,ticker,title\nKalshi,KXPGATOP5,T1,Someone finishes top 5\n")
    monkeypatch.setattr(fetch_kalshi, "OUTPUT_DIR", outdir)
    monkeypatch.setattr(fetch_kalshi, "ALL_PATH", outdir / "all_kalshi.csv")
    monkeypatch.setattr(fetch_kalshi, "SERIES", ["KXPGATOP5", "KXPGAH2H"])
    status = tmp_path / "source_status.json"
    monkeypatch.setattr(fetch_kalshi, "record_status", lambda *a, **k: props_common.record_status(*a, **{**k, "path": status}))

    seen = []

    def fake_get(self, url, params=None):
        seen.append(dict(params or {}))
        if params["series_ticker"] == "KXPGAH2H":
            raise FetchError("HTTP 429", 429)
        return {"markets": [], "cursor": ""}

    monkeypatch.setattr(HttpClient, "get_json", fake_get)
    fetch_kalshi.main([])
    assert seen and all("series_ticker" in p for p in seen)
    assert "Someone finishes top 5" in existing.read_text()
    assert json.loads(status.read_text())["sources"]["kalshi"]["status"] == "error"


def test_kalshi_market_row_mapping():
    row = fetch_kalshi.market_to_row({
        "ticker": "KXPGATOUR-MAST27-JSPI", "event_ticker": "KXPGATOUR-MAST27",
        "title": "Masters Tournament: Jordan Spieth wins", "yes_bid_dollars": "0.0100",
        "yes_ask_dollars": "0.0110", "last_price_dollars": "0.0110", "volume_fp": "10.00",
        "open_interest_fp": "5.00", "status": "active",
    }, "KXPGATOUR", "now")
    assert row["series"] == "KXPGATOUR"
    assert row["yes_bid"] == "0.0100"
    assert row["volume"] == "10.00"


# ------------------------------------------------------------------ PrizePicks

def test_prizepicks_empty_slate_is_offseason_and_preserves_file(tmp_path, monkeypatch):
    out = tmp_path / "prizepicks_golf.csv"
    original = "source,league,player_name,scraped_at\nPrizePicks,PGA,David Duval,2026-12-20T16:09:32+00:00\n"
    out.write_text(original)
    status = tmp_path / "source_status.json"
    monkeypatch.setattr(fetch_prizepicks, "OUTPUT", out)
    monkeypatch.setattr(fetch_prizepicks, "record_status", lambda *a, **k: props_common.record_status(*a, **{**k, "path": status}))
    monkeypatch.setattr(HttpClient, "get_json", lambda self, url, params=None: {"data": [], "links": {}, "meta": {}})
    fetch_prizepicks.main([])
    assert out.read_text() == original
    entry = json.loads(status.read_text())["sources"]["prizepicks"]
    assert entry["status"] == "off_season_empty"
    assert entry["last_success_at"] is None


def test_prizepicks_429_is_error_not_offseason(tmp_path, monkeypatch):
    out = tmp_path / "prizepicks_golf.csv"
    out.write_text("source,player_name\nPrizePicks,Someone\n")
    status = tmp_path / "source_status.json"
    monkeypatch.setattr(fetch_prizepicks, "OUTPUT", out)
    monkeypatch.setattr(fetch_prizepicks, "record_status", lambda *a, **k: props_common.record_status(*a, **{**k, "path": status}))

    def boom(self, url, params=None):
        raise FetchError("HTTP 429", 429)

    monkeypatch.setattr(HttpClient, "get_json", boom)
    fetch_prizepicks.main([])
    assert "Someone" in out.read_text()
    assert json.loads(status.read_text())["sources"]["prizepicks"]["status"] == "error"


def test_prizepicks_parses_projection():
    data = {
        "data": [{
            "id": "99",
            "attributes": {"stat_type": "Strokes", "line_score": 68.5, "odds_type": "standard", "status": "pre_game", "start_time": "t"},
            "relationships": {"new_player": {"data": {"id": "7"}}},
        }],
        "included": [{"type": "new_player", "id": "7", "attributes": {"name": "Rory McIlroy", "position": "G"}}],
    }
    rows = fetch_prizepicks.parse_league(data, "PGA", "now")
    assert rows[0]["player_name"] == "Rory McIlroy"
    assert rows[0]["line_score"] == 68.5


def test_prizepicks_league_ids():
    ids = {l["name"]: l["id"] for l in fetch_prizepicks.GOLF_LEAGUES}
    assert ids == {"PGA": 1, "LPGA": 256, "LIVGOLF": 228, "EUROGOLF": 131}


# ------------------------------------------------------------------ writes

def test_validate_rejects_blank_required_columns():
    rows = [{"id": "1", "player_name": "", "stat_type": "", "line": ""}]
    assert validate_rows(rows, list(rows[0]), ["player_name", "line"])


def test_commit_rows_refuses_blank_overwrite(tmp_path):
    path = tmp_path / "underdog_lines.csv"
    path.write_text("id,player_name,line\n1,Scottie,68.5\n")
    written, note = commit_rows(path, [{"id": "2", "player_name": "", "line": ""}], ["id", "player_name", "line"], ["player_name", "line"])
    assert not written
    assert "refused" in note
    assert "Scottie" in path.read_text()


def test_atomic_write_replaces_and_leaves_no_temp(tmp_path):
    path = tmp_path / "x.csv"
    props_common.atomic_write_csv(path, [{"a": "1", "b": "2"}], ["a", "b"])
    fields, rows = read_csv_rows(path)
    assert fields == ["a", "b"] and rows == [{"a": "1", "b": "2"}]
    assert list(tmp_path.glob(".*.tmp")) == []


def test_commit_skips_when_only_scraped_at_changes(tmp_path):
    path = tmp_path / "k.csv"
    path.write_text("ticker,title,scraped_at\nT,Title,old\n")
    written, note = commit_rows(path, [{"ticker": "T", "title": "Title", "scraped_at": "new"}], ["ticker", "title", "scraped_at"], ["ticker"])
    assert not written
    assert "unchanged" in note
    assert "old" in path.read_text()


# ------------------------------------------------------------------ freshness

def test_freshness_flags_blank_underdog_and_offseason(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "underdog").mkdir(parents=True)
    (data / "prizepicks").mkdir()
    (data / "underdog" / "underdog_lines.csv").write_text(
        "source,id,player_id,stat_type,line,over_odds,under_odds,sport_id,scraped_at\n"
        "Underdog,abc,,,,,,,2026-09-07T20:03:54+00:00\n"
    )
    (data / "prizepicks" / "prizepicks_golf.csv").write_text(
        "source,league,player_name,stat_type,line_score,scraped_at\n"
        "PrizePicks,PGA,David Duval,Strokes,61.5,2026-12-20T16:09:32+00:00\n"
    )
    status = data / "source_status.json"
    status.write_text(json.dumps({"sources": {
        "underdog": {"status": "off_season_empty", "checked_at": "2026-12-25T04:00:00Z", "rows_fetched": 0, "last_success_at": None, "notes": []},
        "prizepicks": {"status": "off_season_empty", "checked_at": "2026-12-25T04:00:00Z", "rows_fetched": 0, "last_success_at": None, "notes": []},
    }}))
    monkeypatch.setattr(update_freshness, "DATA", data)
    payload = update_freshness.build(status)
    ud = payload["files"]["data/underdog/underdog_lines.csv"]
    pp = payload["files"]["data/prizepicks/prizepicks_golf.csv"]
    assert ud["status"] == "error"
    assert ud["last_non_empty_update"] is None
    assert pp["status"] == "off_season_empty"
    assert pp["last_non_empty_update"] == "2026-12-20T16:09:32+00:00"
    assert payload["sources"]["prizepicks"]["status"] == "off_season_empty"


# ------------------------------------------------------------------ safe_push guard

def test_safe_push_refuses_feature_branch(tmp_path):
    script = ROOT / "scripts" / "safe_push.sh"
    env = {"GITHUB_REF": "refs/heads/fix/props-pipeline-reliability", "GITHUB_REF_NAME": "fix/props-pipeline-reliability", "PATH": "/usr/bin:/bin"}
    res = subprocess.run(["bash", str(script), "data"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert res.returncode == 0
    assert "Refusing to push to main" in res.stdout
