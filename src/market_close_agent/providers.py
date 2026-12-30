import http.client
import json
import logging
import math
import random
import re
import socket
import ssl
import time
from collections.abc import Callable
from datetime import date, datetime
from datetime import time as clock_time
from html import unescape
from hashlib import md5
from typing import Any, TypeVar
from urllib.parse import urlencode, urlparse
from zipfile import BadZipFile

import akshare as ak
import requests
from akshare.exceptions import AkshareException, RateLimitError

from .benchmarks import EASTMONEY_INDEX_SECIDS, ETF_CODES, TENCENT_INDEX_SYMBOLS
from .cffex import (
    VARIETIES,
    RankPosition,
    aggregate_positions,
    parse_position_rank,
    parse_rank_table,
)
from .models import (
    SHANGHAI,
    Bar,
    CloseLimits,
    DataUnavailable,
    DatedYield,
    MarketTotals,
    Quote,
    compact,
)
from .morning import FOREIGN_QUOTES, US_INDEX_QUOTES
from .rate_limit import (
    EASTMONEY_SOURCE_MIN_INTERVAL,
    EASTMONEY_SOURCES,
    EastmoneyRateLimiter,
    retry_after_seconds,
)
from .store import Store

T = TypeVar("T")
TENCENT_RANK = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
TENCENT_QUOTE = "https://qt.gtimg.cn/q="
EASTMONEY_LIST = "https://82.push2.eastmoney.com/api/qt/clist/get"
THS_ALL_A_HISTORY = "https://d.10jqka.com.cn/v4/line/bk_883957/01"
EASTMONEY_TREASURY = "https://datacenter.eastmoney.com/api/data/get"
EASTMONEY_INDEX_HISTORY = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
CSINDEX_INDEX_QUOTE = "https://www.csindex.com.cn/csindex-home/perf/index-perf-oneday"
SINA_FOREIGN_QUOTE = "https://hq.sinajs.cn/"
COINGECKO_PRICE = "https://api.coingecko.com/api/v3/simple/price"
BINANCE_24H = "https://api.binance.com/api/v3/ticker/24hr"
CFETS_PARITY = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-ccpr/CcprHisNew"
CFFEX_RANK = "http://www.cffex.com.cn/sj/ccpm/{day:%Y%m/%d}/{variety}_1.csv"
MARKET_SOURCES = ("tencent", "eastmoney")
HISTORY_SOURCES = ("sina", "tencent", "eastmoney")
ANCHORS = ("sh600519", "sz000001")
RETRYABLE_STATUS = frozenset({500, 502, 503, 504})
MAX_HTTP_ATTEMPTS = 3
DEFAULT_TIMEOUT = (8, 20)
SSE_TIMEOUT = (20, 30)
LOG = logging.getLogger(__name__)


class RetryableHTTPError(RuntimeError):
    def __init__(self, error: Exception):
        super().__init__(str(error))
        self.error = error


def request_timeout(source: str) -> tuple[int, int]:
    return SSE_TIMEOUT if source in {"sse", "szse"} else DEFAULT_TIMEOUT


FAKE_IP_PREFIXES = ("198.18.", "198.19.")
PUBLIC_IP_CACHE: dict[str, list[str]] = {}


def resolved_ip(host: str) -> str | None:
    try:
        return socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)[0][4][0]
    except OSError:
        return None


def uses_fake_ip(host: str) -> bool:
    ip = resolved_ip(host) or ""
    return ip.startswith(FAKE_IP_PREFIXES)


def resolve_public_ipv4(host: str) -> list[str]:
    cached = PUBLIC_IP_CACHE.get(host)
    if cached:
        return list(cached)
    addresses: list[str] = []
    resolvers = (
        ("https://dns.google/resolve", {"name": host, "type": "A"}, None),
        (
            "https://cloudflare-dns.com/dns-query",
            {"name": host, "type": "A"},
            {"accept": "application/dns-json"},
        ),
        ("https://dns.alidns.com/resolve", {"name": host, "type": "1"}, None),
        (
            "https://doh.pub/dns-query",
            {"name": host, "type": "A"},
            {"accept": "application/dns-json"},
        ),
    )
    for url, params, headers in resolvers:
        try:
            response = requests.get(
                url, params=params, headers=headers, timeout=DEFAULT_TIMEOUT
            )
            response.raise_for_status()
            answers = response.json().get("Answer") or []
        except (requests.RequestException, ValueError, TypeError):
            continue
        for item in answers:
            value = str(item.get("data") or "")
            if (
                item.get("type") == 1
                and value
                and not value.startswith(FAKE_IP_PREFIXES)
                and value not in addresses
            ):
                addresses.append(value)
    if not addresses:
        raise DataUnavailable(f"{host} 公共DNS没有返回可用地址")
    PUBLIC_IP_CACHE[host] = addresses
    return list(addresses)


def get_via_real_ip(
    url: str,
    params: dict[str, Any] | None,
    headers: dict[str, str] | None,
    timeout: tuple[int, int],
) -> requests.Response:
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        raise DataUnavailable(f"无法解析请求地址：{url}")
    query = urlencode(params or {}, doseq=True)
    path = parsed.path or "/"
    if query:
        path = f"{path}?{query}"
    request_headers = {"Host": host, "Connection": "close"}
    if headers:
        request_headers.update(headers)
    last_error: Exception | None = None
    for ip in resolve_public_ipv4(host):
        connection = None
        try:
            sock = socket.create_connection((ip, parsed.port or 443), timeout[0])
            context = ssl.create_default_context()
            wrapped = context.wrap_socket(sock, server_hostname=host)
            connection = http.client.HTTPSConnection(host, timeout=timeout[1])
            connection.sock = wrapped
            connection.request("GET", path, headers=request_headers)
            raw = connection.getresponse()
            body = raw.read()
            status = raw.status
            raw_headers = raw.getheaders()
        except OSError as error:
            last_error = error
            PUBLIC_IP_CACHE.pop(host, None)
            continue
        finally:
            if connection is not None:
                connection.close()
        response = requests.Response()
        response.status_code = status
        response._content = body
        response.url = url if not query else f"{url}?{query}"
        response.headers = requests.structures.CaseInsensitiveDict(raw_headers)
        response.encoding = "utf-8"
        return response
    raise DataUnavailable(f"{host} 直连失败：{last_error}")


class Requests:
    def __init__(self, store: Store, interval: float):
        self.store = store
        self.interval = interval
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/128.0 Safari/537.36"
                ),
                "Accept": "application/json,text/plain,*/*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Connection": "keep-alive",
            }
        )
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=1, pool_maxsize=1, max_retries=0
        )
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        self.last_call: dict[str, float] = {}
        self.eastmoney_limiter = EastmoneyRateLimiter(store)

    def close(self) -> None:
        self.session.close()

    def call(self, source: str, operation: Callable[[], T]) -> T:
        for attempt in range(MAX_HTTP_ATTEMPTS):
            until = self.store.get("cooldown", source) or 0
            if until > time.time():
                raise DataUnavailable(
                    f"{source} cooling down for {math.ceil(until - time.time())} s"
                )
            try:
                return self._invoke_with_pacing(source, operation)
            except RetryableHTTPError as error:
                if attempt == MAX_HTTP_ATTEMPTS - 1:
                    raise DataUnavailable(f"{source}: {error.error}") from error.error
                delay = min(8, 1 * 2**attempt) + random.uniform(0, 0.5)
                time.sleep(delay)
        raise AssertionError("unreachable")

    def _invoke_with_pacing(self, source: str, operation: Callable[[], T]) -> T:
        if source in EASTMONEY_SOURCES:
            with self.eastmoney_limiter.slot(
                max(
                    self.interval,
                    EASTMONEY_SOURCE_MIN_INTERVAL.get(source, 0),
                )
            ):
                return self._invoke(source, operation)
        wait = self.interval - (
            time.monotonic() - self.last_call.get(source, -math.inf)
        )
        if wait > 0:
            time.sleep(wait)
        self.last_call[source] = time.monotonic()
        return self._invoke(source, operation)

    def _invoke(self, source: str, operation: Callable[[], T]) -> T:
        try:
            return operation()
        except requests.HTTPError as error:
            response = error.response
            if response is not None:
                if response.status_code == 429:
                    retry_after = retry_after_seconds(
                        response.headers.get("Retry-After", "")
                    )
                    self.cool_down(source, retry_after or 300)
                elif response.status_code in RETRYABLE_STATUS:
                    raise RetryableHTTPError(error) from error
            raise DataUnavailable(f"{source}: {error}") from error
        except RateLimitError as error:
            self.cool_down(source)
            raise DataUnavailable(f"{source}: {error}") from error
        except requests.ConnectionError as error:
            if source in EASTMONEY_SOURCES:
                # The push2 servers may disconnect without returning an HTTP status when throttled.
                self.cool_down(source)
                raise DataUnavailable(f"{source}: {error}") from error
            raise RetryableHTTPError(error) from error
        except requests.Timeout as error:
            raise RetryableHTTPError(error) from error
        except OSError as error:
            raise RetryableHTTPError(error) from error
        except (
            AkshareException,
            requests.RequestException,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
        ) as error:
            raise DataUnavailable(f"{source}: {error}") from error

    def cool_down(self, source: str, seconds: int = 300) -> None:
        self.store.put("cooldown", source, time.time() + max(300, seconds))

    def get(
        self,
        source: str,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> requests.Response:
        def send() -> requests.Response:
            host = urlparse(url).hostname or ""
            timeout = request_timeout(source)
            if source == "szse" and uses_fake_ip(host):
                response = get_via_real_ip(url, params, headers, timeout)
            else:
                response = self.session.get(
                    url, params=params, headers=headers, timeout=timeout
                )
            response.raise_for_status()
            return response

        return self.call(source, send)

    def post_form(
        self, source: str, url: str, fields: dict[str, str], headers: dict[str, str],
    ) -> requests.Response:
        def send() -> requests.Response:
            response = self.session.post(
                url, data=fields, headers=headers, timeout=request_timeout(source)
            )
            response.raise_for_status()
            return response

        return self.call(source, send)

    def post(
        self,
        source: str,
        url: str,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> requests.Response:
        def send() -> requests.Response:
            response = self.session.post(
                url, json=payload, headers=headers, timeout=request_timeout(source)
            )
            response.raise_for_status()
            return response

        return self.call(source, send)


def numeric(value: object) -> float | None:
    if value is None or value in ("", "-", "--"):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def market_cap(value: object, multiplier: int = 1) -> float | None:
    cap = numeric(value)
    return cap * multiplier if cap is not None and cap > 0 else None


def tencent_quotes(response: requests.Response) -> dict[str, list[str]]:
    return {
        symbol: payload.split("~")
        for symbol, payload in re.findall(
            r'v_(\w+)="([^"]+)"', response.content.decode("gb18030")
        )
    }


def quote(
    symbol: str,
    name: str,
    close: object,
    change: object,
    volume_lots: object,
    amount: object,
    amount_multiplier: int = 1,
    market_cap_cny: float | None = None,
) -> Quote:
    volume = numeric(volume_lots)
    turnover = numeric(amount)
    if (volume is not None and volume < 0) or (turnover is not None and turnover < 0):
        raise DataUnavailable(f"negative trading metric for {symbol}")
    return Quote(
        symbol=symbol,
        name=name,
        close_cny=numeric(close),
        change_pct=numeric(change),
        volume_shares=round(volume * 100) if volume is not None else None,
        turnover_cny=turnover * amount_multiplier if turnover is not None else None,
        market_cap_cny=market_cap_cny,
    )


class Providers:
    def __init__(self, transport: Requests):
        self.transport = transport
        ak.set_timeout((8, 20))

    def market(self, source: str, day: date) -> list[Quote]:
        try:
            rows = (
                self.tencent_market(day)
                if source == "tencent"
                else self.eastmoney_market(day)
            )
        except (ValueError, TypeError, IndexError, KeyError, OverflowError) as error:
            raise DataUnavailable(f"{source} snapshot schema: {error}") from error
        symbols = {row["symbol"] for row in rows}
        if len(rows) != len(symbols) or len(rows) < 4000:
            raise DataUnavailable(
                f"{source}: snapshot has duplicates or insufficient coverage"
            )
        if any(
            not re.fullmatch(r"(?:sh|sz|bj)[0-9]{6}", symbol) for symbol in symbols
        ) or {symbol[:2] for symbol in symbols} != {"sh", "sz", "bj"}:
            raise DataUnavailable(
                f"{source}: snapshot has invalid symbols or is missing an exchange"
            )
        if not any(
            row["volume_shares"] and row["change_pct"] is not None for row in rows
        ):
            raise DataUnavailable(f"{source}: no usable traded quotes")
        return rows

    def tencent_market(self, day: date) -> list[Quote]:
        page_size = 200
        offset = 0
        total = None
        rows = []
        while total is None or offset < total:
            payload = self.transport.get(
                "tencent",
                TENCENT_RANK,
                {
                    "_appver": "11.17.0",
                    "board_code": "aStock",
                    "sort_type": "price",
                    "direct": "down",
                    "offset": offset,
                    "count": page_size,
                },
            ).json()
            if payload["code"] != 0:
                raise DataUnavailable(f"Tencent rank error {payload['code']}")
            data = payload["data"]
            total = check_page(total, data["total"])
            page = data["rank_list"]
            if data["offset"] != offset or len(page) != min(page_size, total - offset):
                raise DataUnavailable(f"Tencent rank page is incomplete at {offset}")
            rows.extend(
                quote(
                    item["code"],
                    item["name"],
                    item["zxj"],
                    item["zdf"],
                    item["volume"],
                    item["turnover"],
                    amount_multiplier=10_000,
                    market_cap_cny=market_cap(item.get("zsz"), 100_000_000),
                )
                for item in page
            )
            offset += len(page)

        # The ranking feed omits timestamps. Compare liquid SH/SZ rows with dated Tencent quotes.
        response = self.transport.get("tencent", TENCENT_QUOTE + ",".join(ANCHORS))
        ranked_anchors = {
            row["symbol"]: row for row in rows if row["symbol"] in ANCHORS
        }
        anchor_quotes = tencent_quotes(response)
        for symbol in ANCHORS:
            fields = anchor_quotes[symbol]
            updated = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
            rank = ranked_anchors[symbol]
            if (
                updated.date() != day
                or updated.time() < clock_time(15)
                or float(fields[3]) != rank["close_cny"]
                or int(fields[6]) * 100 != rank["volume_shares"]
            ):
                raise DataUnavailable(
                    f"Tencent rank did not match the dated close for {symbol}"
                )
        return rows

    def eastmoney_market(self, day: date) -> list[Quote]:
        rows = []
        total = None
        page_size = 100
        number = 1
        while total is None or len(rows) < total:
            payload = self.transport.get(
                "eastmoney",
                EASTMONEY_LIST,
                {
                    "pn": number,
                    "pz": page_size,
                    "po": 1,
                    "np": 1,
                    "ut": "bd1d9ddb04089700cf9c27f6f7426281",
                    "fltt": 2,
                    "invt": 2,
                    "fid": "f12",
                    "fs": "m:0 t:6,m:0 t:80,m:1 t:2,m:1 t:23,m:0 t:81 s:2048",
                    "fields": "f2,f3,f5,f6,f12,f13,f14,f20,f124",
                },
            ).json()
            if payload["rc"] != 0:
                raise DataUnavailable(f"Eastmoney snapshot error {payload['rc']}")
            data = payload["data"]
            total = check_page(total, data["total"])
            page = data["diff"]
            if len(page) != min(page_size, total - len(rows)):
                raise DataUnavailable(f"Eastmoney snapshot page {number} is incomplete")
            for item in page:
                code = item["f12"]
                if code.startswith(("43", "83", "87", "88", "92")):
                    exchange = "bj"
                else:
                    exchange = {0: "sz", 1: "sh"}[item["f13"]]
                row = quote(
                    exchange + code,
                    item["f14"],
                    item["f2"],
                    item["f3"],
                    item["f5"],
                    item["f6"],
                    market_cap_cny=market_cap(item.get("f20")),
                )
                if row["volume_shares"]:
                    updated = datetime.fromtimestamp(int(item["f124"]), SHANGHAI)
                    if updated.date() != day:
                        raise DataUnavailable(
                            f"Eastmoney snapshot has a stale traded row for {row['symbol']}"
                        )
                rows.append(row)
            number += 1
        return rows

    def closing_limits(self, day: date, traded: list[Quote]) -> CloseLimits:
        close_by_symbol = {row["symbol"]: row["close_cny"] for row in traded}
        symbols = list(close_by_symbol)
        batch_size = 250
        up = down = 0
        try:
            for offset in range(0, len(symbols), batch_size):
                batch = symbols[offset : offset + batch_size]
                response = self.transport.get(
                    "tencent", TENCENT_QUOTE + ",".join(batch)
                )
                quotes = tencent_quotes(response)
                for symbol in batch:
                    fields = quotes[symbol]
                    updated = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
                    close = numeric(fields[3])
                    if (
                        updated.date() != day
                        or updated.time() < clock_time(15)
                        or close is None
                        or close != close_by_symbol[symbol]
                    ):
                        raise DataUnavailable(
                            f"Tencent close did not match for {symbol}"
                        )
                    upper, lower = numeric(fields[47]), numeric(fields[48])
                    # Tencent uses -1 for both bounds when the stock has no daily limit.
                    if upper == lower == -1:
                        continue
                    if (
                        upper is None
                        or lower is None
                        or not (0 < lower < upper and lower <= close <= upper)
                    ):
                        raise DataUnavailable(
                            f"Tencent price limits are invalid for {symbol}"
                        )
                    up += close == upper
                    down += close == lower
        except (ValueError, TypeError, IndexError, KeyError) as error:
            raise DataUnavailable(
                f"Tencent price limit quote schema: {error}"
            ) from error
        return CloseLimits(up=up, down=down)

    def market_totals(self, day: date) -> MarketTotals:
        key = compact(day)
        try:
            for period in ("last", str(day.year)):
                response = self.transport.get("ths", f"{THS_ALL_A_HISTORY}/{period}.js")
                prefix = f"quotebridge_v4_line_bk_883957_01_{period}("
                content = response.text.strip().removesuffix(";")
                if not content.startswith(prefix) or not content.endswith(")"):
                    raise ValueError("unexpected full-market history response")
                records = json.loads(content[len(prefix) : -1])["data"]
                for line in records.split(";"):
                    fields = line.split(",")
                    if fields[0] != key:
                        continue
                    volume, turnover = int(fields[5]), numeric(fields[6])
                    if volume <= 0 or turnover is None or turnover <= 0:
                        raise ValueError(f"invalid full-market totals for {day}")
                    return MarketTotals(volume_shares=volume, turnover_cny=turnover)
        except (ValueError, TypeError, IndexError, KeyError, AttributeError) as error:
            raise DataUnavailable(f"THS full-market history schema: {error}") from error
        raise DataUnavailable(f"No THS full-market totals for {day}")

    def calendar(self) -> list[str]:
        frame = self.transport.call("sina", ak.calendar_trade_date_hist_sina)
        try:
            dates = sorted({value.isoformat() for value in frame["trade_date"]})
        except (KeyError, AttributeError) as error:
            raise DataUnavailable(f"Sina calendar schema: {error}") from error
        if not dates:
            raise DataUnavailable("Sina calendar is empty")
        return dates

    def index_pe_history(self, code: str, start: date, end: date) -> dict[str, float]:
        if code == "399006":
            def load_chinext() -> dict[str, float]:
                from akshare.stock.valuation.stock_a_pe_and_pb import get_cookie_csrf

                url = "https://legulegu.com/api/stockdata/index-basic-pe"
                response = requests.get(
                    url,
                    params={"token": md5(date.today().isoformat().encode()).hexdigest(),
                            "indexCode": "399006.SZ"},
                    **get_cookie_csrf(url="https://legulegu.com/stockdata/index-basic?indexCode=399006.SZ"),
                    timeout=20,
                )
                response.raise_for_status()
                return {
                    row["date"]: pe for row in response.json()["data"]
                    if start.isoformat() <= row["date"] <= end.isoformat()
                    and (pe := numeric(row["addTtmPe"])) is not None and pe > 0
                }

            return self.transport.call("legulegu", load_chinext)

        def load() -> dict[str, float]:
            frame = ak.index_hist_csindex(
                symbol=code, start_date=compact(start), end_date=compact(end)
            )
            prices = frame[["日期", "滚动市盈率"]]
            return {
                day.isoformat(): pe
                for day, value in prices.itertuples(index=False, name=None)
                if (pe := numeric(value)) is not None and pe > 0
            }

        return self.transport.call("csindex", load)

    def index_closes(self, code: str, start: date, end: date) -> dict[str, float]:
        def official() -> dict[str, float]:
            shenzhen = code.startswith("399")
            adapter = ak.index_hist_cni if shenzhen else ak.index_hist_csindex
            close_column = "收盘价" if shenzhen else "收盘"
            frame = adapter(
                symbol=code, start_date=compact(start), end_date=compact(end)
            )
            return {
                day.isoformat(): close
                for day, raw_close in frame[["日期", close_column]].itertuples(
                    index=False, name=None
                )
                if start <= day <= end
                and (close := numeric(raw_close)) is not None
                and close > 0
            }

        if code == "932000":
            return self.transport.call("csindex", official)

        symbol = "sh000001" if code == "000001" else TENCENT_INDEX_SYMBOLS[code]

        def tencent() -> dict[str, float]:
            frame = ak.index_zh_daily_tx(
                symbol=symbol, start_date=compact(start), end_date=compact(end)
            )
            return {
                day.isoformat(): close
                for day, raw_close in frame[["date", "close"]].itertuples(
                    index=False, name=None
                )
                if start <= day <= end
                and (close := numeric(raw_close)) is not None
                and close > 0
            }

        def sina() -> dict[str, float]:
            frame = ak.index_zh_daily_sina(symbol=symbol)
            return {
                day.isoformat(): close
                for day, raw_close in frame[["date", "close"]].itertuples(
                    index=False, name=None
                )
                if start <= day <= end
                and (close := numeric(raw_close)) is not None
                and close > 0
            }

        try:
            return self.transport.call("tencent", tencent)
        except DataUnavailable:
            try:
                return self.transport.call("sina", sina)
            except DataUnavailable:
                return self.transport.call("csindex", official)

    def index_quotes(self, day: date) -> dict[str, float]:
        closes = {}
        pending = dict(TENCENT_INDEX_SYMBOLS)
        for _ in range(2):
            url = TENCENT_QUOTE + ",".join(pending.values())
            quotes = tencent_quotes(self.transport.get("tencent", url))
            for code, symbol in list(pending.items()):
                fields = quotes.get(symbol)
                if fields is None or len(fields) <= 32:
                    continue
                try:
                    updated = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
                except (ValueError, IndexError):
                    continue
                close = numeric(fields[3])
                if (
                    updated.date() == day
                    and updated.time() >= clock_time(15)
                    and close is not None
                    and close > 0
                ):
                    closes[code] = close
                    pending.pop(code, None)
            if not pending:
                break

        for code in ("932000", *pending):
            response = self.transport.get(
                "csindex", CSINDEX_INDEX_QUOTE, {"indexCode": code}
            )
            try:
                header = response.json()["data"]["intraDayHeader"]
                observed = date.fromisoformat(header["tradeDate"])
                quote_time = clock_time.fromisoformat(header["tradeTime"])
                close = numeric(header["current"])
            except (ValueError, TypeError, KeyError, IndexError):
                continue
            if (
                observed == day
                and quote_time >= clock_time(15)
                and close is not None
                and close > 0
            ):
                closes[code] = close
        return closes

    def _morning_us_indices(self) -> list[dict[str, Any]]:
        index_response = self.transport.get(
            "tencent", TENCENT_QUOTE + ",".join(US_INDEX_QUOTES)
        )
        index_payloads = tencent_quotes(index_response)
        us_indices = []
        for symbol, name in US_INDEX_QUOTES.items():
            fields = index_payloads.get(symbol)
            if fields is None or len(fields) <= 32:
                continue
            price = numeric(fields[3])
            previous = numeric(fields[4])
            if price is None or previous is None or previous <= 0:
                continue
            us_indices.append(
                {
                    "name": name,
                    "price": price,
                    "change_pct": (price / previous - 1) * 100,
                    "unit": "点",
                    "quote_time": fields[30],
                }
            )
        return us_indices

    def _morning_foreign_quotes(self) -> list[dict[str, Any]]:
        symbols = ",".join(f"hf_{code}" for code in FOREIGN_QUOTES)
        foreign_response = self.transport.get(
            "sina",
            f"{SINA_FOREIGN_QUOTE}?list={symbols}",
            headers={"Referer": "https://finance.sina.com.cn/"},
        )
        foreign_payloads = dict(
            re.findall(
                r'var hq_str_hf_(\w+)="([^"]*)";',
                foreign_response.content.decode("gb18030"),
            )
        )
        foreign = []
        for code, (name, unit) in FOREIGN_QUOTES.items():
            raw = foreign_payloads.get(code, "")
            fields = raw.split(",")
            if len(fields) < 14:
                continue
            price = numeric(fields[0])
            previous = numeric(fields[7])
            if price is None or previous is None or previous <= 0:
                continue
            quote_time = " ".join(
                part for part in (fields[12], fields[6]) if part and part != "--"
            )
            foreign.append(
                {
                    "name": name,
                    "price": price,
                    "change_pct": (price / previous - 1) * 100,
                    "unit": unit,
                    "quote_time": quote_time,
                }
            )
        return foreign

    def morning_market_quotes(self) -> dict[str, list[dict[str, Any]]]:
        try:
            us_indices = self._morning_us_indices()
        except DataUnavailable as error:
            LOG.warning("US index quotes unavailable: %s", error)
            us_indices = []
        try:
            foreign = self._morning_foreign_quotes()
        except DataUnavailable as error:
            LOG.warning("Foreign market quotes unavailable: %s", error)
            foreign = []
        return {"us_indices": us_indices, "foreign": foreign}

    def bitcoin_quote(self) -> dict[str, Any] | None:
        try:
            response = self.transport.get(
                "coingecko",
                COINGECKO_PRICE,
                {
                    "ids": "bitcoin",
                    "vs_currencies": "usd",
                    "include_24hr_change": "true",
                    "include_last_updated_at": "true",
                },
            )
            data = response.json()["bitcoin"]
            price = numeric(data["usd"])
            if price is None or price <= 0:
                raise DataUnavailable("CoinGecko returned an invalid Bitcoin price")
            changed = numeric(data.get("usd_24h_change"))
            updated = datetime.fromtimestamp(data["last_updated_at"], SHANGHAI)
            return {
                "name": "比特币",
                "price": price,
                "change_pct": changed,
                "unit": "USD",
                "quote_time": updated.isoformat(),
            }
        except (DataUnavailable, ValueError, TypeError, KeyError) as error:
            LOG.warning("CoinGecko unavailable, trying Binance: %s", error)
        try:
            response = self.transport.get("binance", BINANCE_24H, {"symbol": "BTCUSDT"})
            data = response.json()
            price = numeric(data["lastPrice"])
            if price is None or price <= 0:
                raise DataUnavailable("Binance returned an invalid Bitcoin price")
            updated = datetime.fromtimestamp(int(data["closeTime"]) / 1000, SHANGHAI)
            return {
                "name": "比特币",
                "price": price,
                "change_pct": numeric(data.get("priceChangePercent")),
                "unit": "USDT",
                "quote_time": updated.isoformat(),
            }
        except (DataUnavailable, ValueError, TypeError, KeyError) as error:
            LOG.warning("Bitcoin quote unavailable: %s", error)
            return None

    def eastmoney_index_closes(
        self, code: str, start: date, end: date
    ) -> dict[str, float]:
        try:
            response = self.transport.get(
                "eastmoney_index",
                EASTMONEY_INDEX_HISTORY,
                {
                    "secid": EASTMONEY_INDEX_SECIDS[code],
                    "fields1": "f1,f2,f3,f4,f5",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
                    "klt": "101",
                    "fqt": "0",
                    "beg": compact(start),
                    "end": compact(end),
                    "ut": "7eea3edcaed734bea9cbfc24409ed989",
                },
            )
            data = response.json()["data"]
            if not data:
                raise DataUnavailable(f"Eastmoney has no history for {code}")
            closes = {}
            for line in data["klines"]:
                fields = line.split(",")
                observed = date.fromisoformat(fields[0])
                close = numeric(fields[2])
                if start <= observed <= end and close is not None and close > 0:
                    closes[observed.isoformat()] = close
            return closes
        except DataUnavailable:
            raise
        except (ValueError, TypeError, KeyError, IndexError) as error:
            raise DataUnavailable(
                f"Eastmoney index history schema for {code}: {error}"
            ) from error

    def sse_etf_shares(
        self, day: date, codes: set[str] | None = None
    ) -> dict[str, int]:
        requested = ETF_CODES["sse"] if codes is None else codes

        def load() -> dict[str, int]:
            frame = ak.fund_etf_scale_sse(date=compact(day))
            return {
                code: round(shares)
                for observation, code, raw in frame[
                    ["统计日期", "基金代码", "基金份额"]
                ].itertuples(index=False, name=None)
                if observation == day
                and code in requested
                and (shares := numeric(raw)) is not None
                and shares > 0
            }

        return self.transport.call("sse", load)

    def szse_etf_shares(
        self, start: date, end: date, codes: set[str] | None = None
    ) -> dict[str, dict[str, int]]:
        requested = ETF_CODES["szse"] if codes is None else codes

        def load() -> dict[str, dict[str, int]]:
            try:
                frame = ak.fund_scale_daily_szse(
                    start_date=compact(start), end_date=compact(end), symbol="ETF"
                )
            except BadZipFile as error:
                raise DataUnavailable(
                    "SZSE did not return an ETF share workbook"
                ) from error
            by_date: dict[str, dict[str, int]] = {}
            rows = frame.loc[
                frame["基金代码"].isin(requested),
                ["日期", "基金代码", "基金份额"],
            ]
            for observation, code, raw in rows.itertuples(index=False, name=None):
                shares = numeric(raw)
                if start <= observation <= end and shares is not None and shares > 0:
                    by_date.setdefault(observation.isoformat(), {})[code] = round(
                        shares
                    )
            return by_date

        return self.transport.call("szse", load)

    def usd_cny_parity(self, day: date) -> float | None:
        key = day.isoformat()
        try:
            response = self.transport.get(
                "cfets",
                CFETS_PARITY,
                {
                    "startDate": key,
                    "endDate": key,
                    "pageNum": 1,
                    "pageSize": 10,
                    "currency": "USD/CNY",
                    "lang": "CN",
                },
            )
            payload = response.json()
            if payload["head"]["rep_code"] != "200" or payload["data"][
                "searchlist"
            ] != ["USD/CNY"]:
                raise DataUnavailable(f"CFETS did not return USD/CNY for {day}")
            for row in payload["records"]:
                if row["date"] == key:
                    rate = numeric(row["values"][0])
                    return rate if rate is not None and rate > 0 else None
            return None
        except (ValueError, TypeError, KeyError, IndexError) as error:
            raise DataUnavailable(f"CFETS USD/CNY parity schema: {error}") from error

    def exchange_a_share_cap(self, day: date) -> float:
        try:
            sh = self.transport.get(
                "sse", "https://query.sse.com.cn/commonQuery.do",
                {"sqlId": "COMMON_SSE_SJ_GPSJ_CJGK_MRGK_C", "PRODUCT_CODE": "01,03",
                 "type": "inParams", "SEARCH_DATE": day.isoformat()},
                {"Referer": "https://www.sse.com.cn/"},
            ).json()["result"]
            sz = self.transport.get(
                "szse", "https://www.szse.cn/api/report/ShowReport/data",
                {"SHOWTYPE": "JSON", "CATALOGID": "1803_sczm", "TABKEY": "tab1",
                 "txtQueryDate": day.isoformat()},
            ).json()[0]
            sh_values = {
                row["PRODUCT_CODE"]: numeric(row["TOTAL_VALUE"])
                for row in sh if row["TRADE_DATE"] == compact(day)
            }
            if sz["metadata"]["subname"] != day.isoformat():
                raise ValueError("unexpected SZSE observation date")
            sz_values = {
                unescape(row["lbmc"]).strip(): numeric(row["sjzz"].replace(",", ""))
                for row in sz["data"] if unescape(row["lbmc"]).strip() in ("主板A股", "创业板A股")
            }
            values = [sh_values["01"], sh_values["03"], sz_values["主板A股"], sz_values["创业板A股"]]
            if any(value is None or value <= 0 for value in values):
                raise ValueError("incomplete A-share capitalization")
            return sum(value for value in values if value is not None) * 1e8
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            raise DataUnavailable(f"SH/SZ A-share capitalization for {day}: {error}") from error

    def annual_nominal_gdp(self, day: date) -> dict[str, int | float]:
        def load() -> dict[str, int | float]:
            frame = ak.macro_china_gdp()
            values = {}
            for period, raw in frame[["季度", "国内生产总值-绝对值"]].itertuples(index=False, name=None):
                match = re.fullmatch(r"(\d{4})年第1-4季度", period)
                if match and (year := int(match[1])) < day.year:
                    value = numeric(raw)
                    if value is not None and value > 0:
                        values[year] = value
            if not values:
                raise DataUnavailable(f"No annual nominal GDP for {day}")
            year = max(values)
            return {"year": year, "cny": values[year] * 1e8}

        return self.transport.call("eastmoney", load)

    def futures_positions(self, day: date) -> list[dict[str, Any]]:
        ranks = [
            row for variety in VARIETIES for row in self.futures_ranks(day, variety)
        ]
        return aggregate_positions(ranks)

    def futures_ranks(self, day: date, variety: str) -> list[RankPosition]:
        try:
            response = self.transport.get(
                "cffex", CFFEX_RANK.format(day=day, variety=variety)
            )
            return parse_position_rank(response.content, day, variety)
        except DataUnavailable as error:
            LOG.warning("CFFEX CSV ranks unavailable for %s %s: %s", day, variety, error)
            try:
                frame = self.transport.call(
                    "cffex",
                    lambda: ak.futures_rank_table_cffex(
                        date=compact(day), symbols=variety
                    ),
                )
                return parse_rank_table(frame, day, variety)
            except DataUnavailable as fallback_error:
                raise DataUnavailable(
                    f"{error}；备用排名表也不可用：{fallback_error}"
                ) from fallback_error

    def index_dividend_yield(self, code: str, day: date) -> float | None:
        # 中证的股息率文件不覆盖创业板指/深证成指，避免每次请求
        # 已确认不存在的文件。
        if code in ("399006", "399001"):
            return None

        def load() -> float | None:
            frame = ak.index_value_csindex(symbol=code)
            for value in frame.loc[frame["日期"] == day, "股息率2"]:
                rate = numeric(value)
                if rate is not None and rate >= 0:
                    return rate
            return None

        return self.transport.call("csindex", load)

    def treasury_yields(self, day: date) -> dict[str, DatedYield]:
        try:
            response = self.transport.get(
                "eastmoney_treasury",
                EASTMONEY_TREASURY,
                {
                    "type": "RPTA_WEB_TREASURYYIELD",
                    "sty": "ALL",
                    "st": "SOLAR_DATE",
                    "sr": "-1",
                    "token": "894050c76af8597a853f5b408b759f5d",
                    "p": 1,
                    "ps": 15,
                    "filter": f"(SOLAR_DATE<='{day.isoformat()}')",
                },
            )
            yields: dict[str, DatedYield] = {}
            for row in response.json()["result"]["data"]:
                observation_day = date.fromisoformat(row["SOLAR_DATE"][:10])
                if observation_day > day:
                    continue
                for country, field in (("cn", "EMM00166466"), ("us", "EMG00001310")):
                    # The U.S. day closes after the same calendar day's A-share session.
                    if country == "us" and observation_day == day:
                        continue
                    rate = numeric(row[field])
                    observed = observation_day.isoformat()
                    existing = yields.get(country)
                    if rate is not None and (
                        existing is None or observed > existing["date"]
                    ):
                        yields[country] = DatedYield(date=observed, percent=rate)
            return yields
        except (ValueError, TypeError, KeyError) as error:
            raise DataUnavailable(
                f"Eastmoney treasury yield schema: {error}"
            ) from error

    def history(self, source: str, symbol: str, start: date, end: date) -> list[Bar]:
        def load() -> list[Bar]:
            start_date, end_date = compact(start), compact(end)
            if source == "sina":
                frame = ak.stock_zh_a_hist_sina(
                    symbol=symbol, start_date=start_date, end_date=end_date
                )
            elif source == "tencent":
                frame = ak.stock_zh_a_hist_tx(
                    symbol=symbol, start_date=start_date, end_date=end_date
                )
            else:
                frame = ak.stock_zh_a_hist_em(
                    symbol=symbol[2:], start_date=start_date, end_date=end_date
                )
                frame = frame.rename(columns={"日期": "date", "成交量": "volume"})
            multiplier = 100 if source == "eastmoney" else 1
            bars = {}
            for raw_day, raw_volume in frame[["date", "volume"]].itertuples(
                index=False, name=None
            ):
                bar_day = date.fromisoformat(str(raw_day)[:10])
                volume = numeric(raw_volume)
                if start <= bar_day <= end and volume is not None and volume >= 0:
                    bars[bar_day] = Bar(
                        trade_date=bar_day.isoformat(),
                        volume_shares=round(volume * multiplier),
                    )
            return [bars[day] for day in sorted(bars)]

        return self.transport.call(source, load)


def check_page(previous: int | None, raw_total: object) -> int:
    total = int(raw_total)
    if not 4000 <= total <= 20_000 or (previous is not None and previous != total):
        raise DataUnavailable(f"unexpected or changing market row count: {total}")
    return total
