#!/usr/bin/env python3
"""Shared helpers for the props fetchers.

- Polite HTTP GET with retries, exponential backoff + jitter, and Retry-After support.
- Atomic, validated, non-destructive CSV writes.
- Per-source run status recorded in data/source_status.json (read by update_freshness.py).

Status values used across the pipeline:
  ok               - fetched real rows and wrote them
  off_season_empty - the source answered normally but has no golf props right now;
                     the last good CSV is kept untouched
  error            - the fetch failed (HTTP error, bad payload, parse failure);
                     the last good CSV is kept untouched
"""
from __future__ import annotations

import csv
import io
import json
import os
import random
import tempfile
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATUS_PATH = DATA / "source_status.json"

STATUS_OK = "ok"
STATUS_OFF_SEASON = "off_season_empty"
STATUS_ERROR = "error"

RETRY_STATUSES = {429, 500, 502, 503, 504}
ERROR_MARKERS = ("too many requests", "upgrade required", "client error", "<html", "<!doctype", "traceback")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class FetchError(Exception):
    """A request failed after retries (or returned an unusable response)."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Retry-After may be seconds or an HTTP date. Returns seconds, or None."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (dt - now).total_seconds())


class HttpClient:
    """requests.Session wrapper: minimum spacing between calls + retry/backoff."""

    def __init__(
        self,
        headers: dict | None = None,
        min_interval: float = 0.5,
        max_retries: int = 4,
        backoff_base: float = 1.5,
        max_backoff: float = 30.0,
        timeout: float = 30.0,
        session: requests.Session | None = None,
        sleep=time.sleep,
        rng=random.random,
    ):
        self.session = session or requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)
        if headers:
            self.session.headers.update(headers)
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.max_backoff = max_backoff
        self.timeout = timeout
        self.sleep = sleep
        self.rng = rng
        self._last_call: float | None = None
        self.calls = 0
        self.retries = 0

    def _throttle(self) -> None:
        if self._last_call is not None and self.min_interval > 0:
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                self.sleep(wait)
        self._last_call = time.monotonic()

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        expo = min(self.max_backoff, self.backoff_base * (2 ** attempt))
        delay = expo * (0.5 + 0.5 * self.rng())  # jitter: 50%-100% of the exponential delay
        if retry_after is not None:
            delay = max(delay, min(retry_after, self.max_backoff * 2))
        return delay

    def get_json(self, url: str, params: dict | None = None):
        return self._get(url, params, expect_json=True)

    def get_text(self, url: str, params: dict | None = None) -> str:
        """Same retry/backoff policy as get_json, but returns the body as text (e.g. CSV feeds)."""
        return self._get(url, params, expect_json=False)

    def _get(self, url: str, params: dict | None, expect_json: bool):
        last_err = "unknown error"
        last_code: int | None = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            self.calls += 1
            retry_after = None
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                last_err = f"network error: {exc.__class__.__name__}: {exc}"
                last_code = None
            else:
                last_code = resp.status_code
                if resp.status_code == 200:
                    if not expect_json:
                        return resp.text
                    try:
                        return resp.json()
                    except ValueError:
                        raise FetchError(f"HTTP 200 but body is not JSON from {url}", 200)
                snippet = (resp.text or "").strip().replace("\n", " ")[:160]
                last_err = f"HTTP {resp.status_code} from {resp.url}: {snippet}"
                if resp.status_code not in RETRY_STATUSES:
                    raise FetchError(last_err, resp.status_code)
                retry_after = parse_retry_after(resp.headers.get("Retry-After"))
            if attempt < self.max_retries:
                self.retries += 1
                delay = self._backoff(attempt, retry_after)
                print(f"    retry {attempt + 1}/{self.max_retries} in {delay:.1f}s ({last_err[:120]})")
                self.sleep(delay)
        raise FetchError(f"gave up after {self.max_retries + 1} attempts: {last_err}", last_code)


def rel_path(path: Path) -> str:
    """Repo-relative path when possible (tests may point outputs at tmp dirs)."""
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


# ---------------------------------------------------------------- CSV helpers

def read_csv_rows(path: Path) -> tuple[list[str], list[dict]]:
    if not path.exists():
        return [], []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        return list(reader.fieldnames or []), rows


def count_data_rows(path: Path) -> int:
    return len(read_csv_rows(path)[1])


def validate_rows(rows: list[dict], fieldnames: list[str], required_non_blank: list[str]) -> str | None:
    """Return an error string if rows are not safe to write, else None."""
    if not rows:
        return "no rows"
    for col in required_non_blank:
        if col not in fieldnames:
            return f"missing required column {col}"
        filled = sum(1 for r in rows if str(r.get(col) or "").strip())
        if filled == 0:
            return f"column {col} is blank in every row"
        if filled < len(rows) * 0.5:
            return f"column {col} is blank in {len(rows) - filled}/{len(rows)} rows"
    for r in rows:
        for v in r.values():
            s = str(v or "").lower()
            if any(m in s for m in ("<!doctype", "<html")):
                return "row contains HTML error text"
    return None


def atomic_write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        # sanity check the temp file before swapping it in
        _, check = read_csv_rows(Path(tmp))
        if len(check) != len(rows):
            raise OSError(f"temp file row count mismatch for {path}")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def atomic_write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, sort_keys=False)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def commit_rows(
    path: Path,
    rows: list[dict],
    fieldnames: list[str],
    required_non_blank: list[str],
    dry_run: bool = False,
) -> tuple[bool, str]:
    """Validate then atomically write. Returns (written, note). Never writes invalid data."""
    problem = validate_rows(rows, fieldnames, required_non_blank)
    if problem:
        return False, f"refused to write {path.name}: {problem}; kept existing file"
    if dry_run:
        return False, f"dry-run: would write {len(rows)} rows to {path.name}"
    # Skip the write when only the scrape timestamp changed, to avoid noisy commits.
    old_fields, old_rows = read_csv_rows(path)
    strip = lambda rs: [{k: v for k, v in r.items() if k != "scraped_at"} for r in rs]
    if old_rows and old_fields == list(fieldnames) and strip(old_rows) == strip(
        [{k: ("" if r.get(k) is None else str(r.get(k))) for k in fieldnames} for r in rows]
    ):
        return False, f"unchanged ({len(rows)} rows) -> {path.name}"
    atomic_write_csv(path, rows, fieldnames)
    return True, f"wrote {len(rows)} rows -> {path.name}"


# ---------------------------------------------------------------- status file

def load_status(path: Path = STATUS_PATH) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return {}
    return {}


def record_status(source: str, status: str, rows_fetched: int, notes: list[str],
                  files: list[str] | None = None, dry_run: bool = False,
                  path: Path = STATUS_PATH) -> dict:
    """Record this run's outcome for one source.

    last_success_at only advances when status == ok (real rows written or confirmed
    unchanged). Empty off-season slates and errors never advance it.
    """
    data = load_status(path)
    sources = data.setdefault("sources", {})
    prev = sources.get(source, {})
    now = utc_now_iso()
    entry = {
        "status": status,
        "checked_at": now,
        "rows_fetched": rows_fetched,
        "last_success_at": now if status == STATUS_OK else prev.get("last_success_at"),
        "last_error_at": now if status == STATUS_ERROR else prev.get("last_error_at"),
        "files": files or prev.get("files", []),
        "notes": notes,
    }
    sources[source] = entry
    data["updated_at"] = now
    if not dry_run:
        # Keep the file byte-identical when nothing meaningful changed, so the
        # half-hourly workflow does not commit timestamp-only churn.
        prev_all = load_status(path)
        if prev_all and _stable(prev_all) == _stable(data):
            return entry
        atomic_write_json(path, data)
    return entry


VOLATILE_KEYS = {"checked_at", "updated_at", "generated_at", "last_success_at", "source_checked_at", "source_last_success_at"}


def _stable(obj):
    if isinstance(obj, dict):
        return {k: _stable(v) for k, v in obj.items() if k not in VOLATILE_KEYS}
    if isinstance(obj, list):
        return [_stable(v) for v in obj]
    if isinstance(obj, str):
        return _COUNT_RE.sub("N", obj)
    return obj


_COUNT_RE = __import__("re").compile(r"\d+")
