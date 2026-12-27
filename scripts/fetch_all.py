#!/usr/bin/env python3
"""Run all props fetchers, then refresh data/freshness.json.

Each fetcher handles its own errors and records its status, so one broken source
never stops the others. Exit code is non-zero only for an unexpected crash.
"""
from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_summary  # noqa: E402
import fetch_fanduel  # noqa: E402
import fetch_kalshi  # noqa: E402
import fetch_polymarket  # noqa: E402
import fetch_prizepicks  # noqa: E402
import fetch_sleeper  # noqa: E402
import fetch_sportsbooks  # noqa: E402
import fetch_underdog  # noqa: E402
import update_freshness  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="fetch and validate but do not write files")
    args = ap.parse_args(argv)
    extra = ["--dry-run"] if args.dry_run else []

    print("=== Starting full props pull ===\n")
    crashed = []
    fetchers = (
        ("kalshi", fetch_kalshi.main),
        ("prizepicks", fetch_prizepicks.main),
        ("underdog", fetch_underdog.main),
        ("polymarket", fetch_polymarket.main),
        ("fanduel", fetch_fanduel.main),
        ("sportsbooks", fetch_sportsbooks.main),
        ("sleeper", fetch_sleeper.main),
        ("summary", build_summary.main),
    )
    for name, fn in fetchers:
        try:
            fn(extra)
        except Exception:  # keep going, but surface the crash
            crashed.append(name)
            print(f"  {name} crashed:")
            traceback.print_exc()
        print()
    update_freshness.main(extra)
    print("\n=== All done ===")
    return 1 if crashed else 0


if __name__ == "__main__":
    sys.exit(main())
