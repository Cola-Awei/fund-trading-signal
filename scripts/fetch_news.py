#!/usr/bin/env python3
"""
Build candidate news targets for a fund product and its manager.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote_plus


def build_targets(code: str, name: str | None, manager: str | None) -> list[dict]:
    terms = [code]
    if name:
        terms.append(name)
    if manager:
        terms.append(manager)

    joined = " ".join(terms)
    return [
        {
            "name": "bing-news-search",
            "category": "news-search",
            "url": f"https://www.bing.com/news/search?q={quote_plus(joined)}",
        },
        {
            "name": "eastmoney-fund-search",
            "category": "portal-search",
            "url": f"https://so.eastmoney.com/web/s?keyword={quote_plus(joined)}",
        },
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Build candidate news targets.")
    parser.add_argument("code", help="Fund code")
    parser.add_argument("--name", help="Fund name")
    parser.add_argument("--manager", help="Manager name")
    parser.add_argument(
        "--report-date",
        default=datetime.now().date().isoformat(),
        help="Date used to build the prior-evening news window",
    )
    parser.add_argument("--output", type=Path, help="Write JSON to a file")
    args = parser.parse_args()

    report_date = datetime.fromisoformat(args.report_date).date()
    payload = {
        "code": args.code,
        "name": args.name,
        "manager": args.manager,
        "window_local": {
            "start": (datetime.combine(report_date - timedelta(days=1), datetime.min.time()).replace(hour=18)).isoformat(timespec="minutes"),
            "end": (datetime.combine(report_date, datetime.min.time()).replace(hour=15, minute=30)).isoformat(timespec="minutes"),
        },
        "targets": build_targets(args.code, args.name, args.manager),
    }

    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
