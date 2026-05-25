#!/usr/bin/env python3
"""
Build candidate disclosure targets for a fund code and optionally snapshot pages.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)


@dataclass
class SourceTarget:
    name: str
    category: str
    url: str


def classify_fund(code: str) -> tuple[str, str | None]:
    if re.fullmatch(r"\d{6}", code) is None:
        return "unknown", None
    if code.startswith(("51", "56", "58")):
        return "etf", "sh"
    if code.startswith(("15", "16", "18")):
        return "lof", "sz"
    return "otc-fund", None


def disclosure_targets(code: str, instrument_type: str, manager: str | None) -> list[SourceTarget]:
    targets = [
        SourceTarget(
            name="eastmoney-announcement-home",
            category="announcement",
            url="https://fund.eastmoney.com/gonggao/",
        ),
        SourceTarget(
            name="fund-overview",
            category="fund-overview",
            url=f"https://fund.eastmoney.com/{code}.html",
        ),
    ]

    if instrument_type == "etf":
        targets.append(
            SourceTarget(
                name="sse-fund-disclosure",
                category="exchange-disclosure",
                url="https://www.sse.com.cn/disclosure/fund/etf/",
            )
        )
    if instrument_type == "lof":
        targets.append(
            SourceTarget(
                name="szse-lof-market",
                category="exchange-disclosure",
                url="https://investor.szse.cn/fund/marketdata/lof/index.html",
            )
        )

    if manager:
        targets.append(
            SourceTarget(
                name="manager-homepage",
                category="manager-site",
                url=manager,
            )
        )

    return targets


def fetch_page(url: str) -> tuple[int, str]:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=20) as response:
        status = getattr(response, "status", 200)
        html = response.read().decode("utf-8", errors="ignore")
    return status, html


def snapshot_targets(targets: Iterable[SourceTarget], snapshot_dir: Path | None) -> list[dict]:
    results: list[dict] = []
    if snapshot_dir is not None:
        snapshot_dir.mkdir(parents=True, exist_ok=True)

    for target in targets:
        fetched_at = datetime.now(timezone.utc).isoformat()
        try:
            status_code, html = fetch_page(target.url)
            snapshot_path = None
            if snapshot_dir is not None:
                filename = re.sub(r"[^a-z0-9]+", "-", target.name.lower()).strip("-") + ".html"
                path = snapshot_dir / filename
                path.write_text(html, encoding="utf-8")
                snapshot_path = str(path)
            results.append(
                {
                    "name": target.name,
                    "category": target.category,
                    "url": target.url,
                    "status": "ok",
                    "http_status": status_code,
                    "fetched_at_utc": fetched_at,
                    "snapshot_path": snapshot_path,
                }
            )
        except HTTPError as exc:
            results.append(
                {
                    "name": target.name,
                    "category": target.category,
                    "url": target.url,
                    "status": "http_error",
                    "http_status": exc.code,
                    "fetched_at_utc": fetched_at,
                    "snapshot_path": None,
                    "error": str(exc),
                }
            )
        except URLError as exc:
            results.append(
                {
                    "name": target.name,
                    "category": target.category,
                    "url": target.url,
                    "status": "network_error",
                    "http_status": None,
                    "fetched_at_utc": fetched_at,
                    "snapshot_path": None,
                    "error": str(exc.reason),
                }
            )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect candidate announcement pages.")
    parser.add_argument("code", help="Fund code")
    parser.add_argument(
        "--manager-url",
        help="Optional manager homepage URL to include as a target",
    )
    parser.add_argument(
        "--report-date",
        default=datetime.now().date().isoformat(),
        help="Date used to build the previous-evening disclosure window",
    )
    parser.add_argument("--snapshot-dir", type=Path, help="Directory for HTML snapshots")
    parser.add_argument("--output", type=Path, help="Write JSON to a file")
    parser.add_argument("--no-fetch", action="store_true", help="Do not download pages")
    args = parser.parse_args()

    report_date = datetime.fromisoformat(args.report_date).date()
    window_start = datetime.combine(report_date - timedelta(days=1), datetime.min.time()).replace(
        hour=18
    )
    window_end = datetime.combine(report_date, datetime.min.time()).replace(hour=15, minute=30)

    instrument_type, _ = classify_fund(args.code)
    targets = disclosure_targets(args.code, instrument_type, args.manager_url)
    payload = {
        "code": args.code,
        "instrument_type": instrument_type,
        "window_local": {
            "start": window_start.isoformat(timespec="minutes"),
            "end": window_end.isoformat(timespec="minutes"),
        },
        "targets": [asdict(item) for item in targets],
        "fetched": [],
    }

    if not args.no_fetch:
        payload["fetched"] = snapshot_targets(targets, args.snapshot_dir)

    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
