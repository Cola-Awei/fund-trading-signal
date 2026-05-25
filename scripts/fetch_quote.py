#!/usr/bin/env python3
"""
Route a fund code to candidate market-data pages and optionally snapshot raw HTML.

This script does not assume a fixed unofficial API. It helps collect stable inputs
for later normalization by:
1. classifying the fund code,
2. building candidate source URLs,
3. optionally fetching raw HTML pages,
4. recording fetch metadata in JSON.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from html import unescape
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


@dataclass
class FetchResult:
    name: str
    category: str
    url: str
    status: str
    http_status: int | None
    fetched_at_utc: str
    page_title: str | None
    snapshot_path: str | None
    error: str | None


def classify_fund(code: str) -> tuple[str, str | None]:
    """
    基金代码分类规则（按优先级排列）：

    沪市 ETF：51xxxx / 56xxxx / 58xxxx
    沪市封闭/LOF：50xxxx（如 500xxx 沪市封闭基金）
    深市 ETF：159xxx / 16xxxx / 18xxxx（深市 ETF 以 159 开头最常见）
    深市 LOF：161xxx（部分 161 开头为深市 LOF）
    深市上市基金（其他）：15xxxx / 16xxxx / 18xxxx 中非 ETF 部分
    场外基金：其余 6 位纯数字

    注：深市 ETF 和 LOF 代码有重叠，此处以 ETF 优先处理；
    如需精确区分 LOF vs ETF，需查询交易所元数据。
    """
    if re.fullmatch(r"\d{6}", code) is None:
        return "unknown", None

    # 沪市 ETF（51/56/58 开头）
    if code.startswith(("51", "56", "58")):
        return "etf", "sh"

    # 深市 ETF（159xxx 最常见，含 1590xx-1599xx）
    if code.startswith("159"):
        return "etf", "sz"

    # 深市 LOF / 上市基金（16/18 开头，部分 15 开头非 159 的）
    if code.startswith(("161", "162", "163", "164", "165", "166", "167", "168", "169")):
        return "lof", "sz"
    if code.startswith(("150", "151", "152", "153", "154", "155", "156", "157", "158")):
        return "lof", "sz"
    if code.startswith(("16", "18")):
        return "lof", "sz"

    # 沪市封闭式基金（50 开头）
    if code.startswith("50"):
        return "listed-fund", "sh"

    # 其余视为场外基金
    return "otc-fund", None


def quote_targets(code: str, instrument_type: str, market: str | None) -> list[SourceTarget]:
    symbol = f"{market}{code}" if market else code
    targets = [
        SourceTarget(
            name="eastmoney-fund-page",
            category="fund-overview",
            url=f"https://fund.eastmoney.com/{code}.html",
        ),
        SourceTarget(
            name="sina-historical-nav",
            category="historical-nav",
            url=f"https://stock.finance.sina.com.cn/fundInfo/view/FundInfo_LSJZ.php?symbol={code}",
        ),
    ]

    if instrument_type != "otc-fund" and market:
        targets.extend(
            [
                SourceTarget(
                    name="eastmoney-quote",
                    category="quote",
                    url=f"https://quote.eastmoney.com/{symbol}.html",
                ),
                SourceTarget(
                    name="eastmoney-quote-web",
                    category="quote",
                    url=f"https://quote.eastmoney.com/{symbol}.html?jump_to_web=true",
                ),
            ]
        )

    return targets


def fetch_title(url: str) -> tuple[int, str | None, bytes]:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=20) as response:
        status = getattr(response, "status", 200)
        raw = response.read()
    match = re.search(
        rb"<title[^>]*>(.*?)</title>",
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    title = None
    if match:
        title = unescape(match.group(1).decode("utf-8", errors="ignore")).strip()
    return status, title, raw


def ensure_dir(path: Path | None) -> Path | None:
    if path is None:
        return None
    path.mkdir(parents=True, exist_ok=True)
    return path


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def collect_targets(
    targets: Iterable[SourceTarget],
    snapshot_dir: Path | None,
) -> list[FetchResult]:
    results: list[FetchResult] = []
    snapshot_dir = ensure_dir(snapshot_dir)

    for target in targets:
        fetched_at = datetime.now(timezone.utc).isoformat()
        try:
            status_code, title, raw = fetch_title(target.url)
            snapshot_path = None
            if snapshot_dir is not None:
                filename = f"{slugify(target.name)}.html"
                path = snapshot_dir / filename
                path.write_bytes(raw)
                snapshot_path = str(path)
            results.append(
                FetchResult(
                    name=target.name,
                    category=target.category,
                    url=target.url,
                    status="ok",
                    http_status=status_code,
                    fetched_at_utc=fetched_at,
                    page_title=title,
                    snapshot_path=snapshot_path,
                    error=None,
                )
            )
        except HTTPError as exc:
            results.append(
                FetchResult(
                    name=target.name,
                    category=target.category,
                    url=target.url,
                    status="http_error",
                    http_status=exc.code,
                    fetched_at_utc=fetched_at,
                    page_title=None,
                    snapshot_path=None,
                    error=str(exc),
                )
            )
        except URLError as exc:
            results.append(
                FetchResult(
                    name=target.name,
                    category=target.category,
                    url=target.url,
                    status="network_error",
                    http_status=None,
                    fetched_at_utc=fetched_at,
                    page_title=None,
                    snapshot_path=None,
                    error=str(exc.reason),
                )
            )

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect candidate quote pages for a fund code.")
    parser.add_argument("code", help="Fund code, usually six digits")
    parser.add_argument(
        "--snapshot-dir",
        type=Path,
        help="Directory to save raw HTML snapshots",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write JSON output to a file instead of stdout",
    )
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="Only print routing plan without fetching pages",
    )
    args = parser.parse_args()

    instrument_type, market = classify_fund(args.code)
    targets = quote_targets(args.code, instrument_type, market)
    payload = {
        "code": args.code,
        "instrument_type": instrument_type,
        "market": market,
        "targets": [asdict(target) for target in targets],
        "fetched": [],
    }

    if not args.no_fetch:
        payload["fetched"] = [asdict(item) for item in collect_targets(targets, args.snapshot_dir)]

    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
