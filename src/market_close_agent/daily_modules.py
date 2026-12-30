"""Database-backed modules for the closing daily report.

Modules 2/3/5/6/7 of the daily report are computed from the local
warehouse (``.state/exchange.sqlite3``) so every published number can
be recomputed from stored rows: valuation anchors prefer
``index_valuation_daily`` (CSI official PE; Legulegu daily PE for
ChiNext and Shenzhen Component, with the CNI daily snapshot as a
current-value fallback), the equity-bond spread uses CSI 300 PE plus the ChinaBond
10-year yield, the margin ratio uses exchange margin balances over
A-share circulating market cap, futures basis comes from
``cffex_futures_daily`` and the copper-oil ratio from
``commodity_daily`` (LME copper cash / Brent continuous).

A module whose stored history is missing or too short degrades to an
explicit "暂无" note instead of inventing values.  Breadth (advancers,
decliners, median return, limit counts) cannot be backfilled, so each
daily run stores that day's cross-section in ``market_breadth_daily``.
"""

import logging
import sqlite3
from bisect import bisect_right
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any, Callable

from .ingest.database import ExchangeDatabase
from .models import SHANGHAI, VALUATION_INDICES, DataUnavailable

LOG = logging.getLogger(__name__)
DATABASE_NAME = "exchange.sqlite3"
ERP_TITLE = "股债性价比（沪深300）"
MARGIN_TITLE = "两融余额占流通市值比"
COPPER_OIL_TITLE = "铜油比与沪深300"
MARGIN_INTRO = (
    "两融就是融资融券：投资者向券商借钱买股票（融资）或借股票卖出（融券），"
    "两融余额就是还没还清的借款和借券总规模。把这个余额除以 A 股总流通市值，"
    "看的是借钱炒股的钱占整个市场可交易市值的比例。比例往上走，说明杠杆资金"
    "在加码、情绪偏热；比例往下走，说明借钱的人在撤退。杠杆是一把双刃剑，"
    "涨的时候放大收益，跌的时候也会放大抛压，所以这个比例冲到高位时要多一分谨慎。"
)
BREADTH_TABLE = "market_breadth_daily"
BREADTH_COLUMNS = (
    ("trade_date", "TEXT PRIMARY KEY", "交易日期"),
    ("listed_count", "INTEGER", "快照中上市股票家数（沪深京A股）"),
    ("traded_count", "INTEGER", "当日有成交股票家数"),
    ("advancing", "INTEGER", "上涨家数（涨跌幅大于0）"),
    ("declining", "INTEGER", "下跌家数（涨跌幅小于0）"),
    ("unchanged", "INTEGER", "平盘家数（涨跌幅等于0）"),
    ("median_return_pct", "REAL", "个股涨跌幅中位数，单位%"),
    ("limit_up", "INTEGER", "涨停家数（收盘价等于涨停价，含ST，无涨跌幅限制股票不计）"),
    ("limit_down", "INTEGER", "跌停家数（收盘价等于跌停价，含ST，无涨跌幅限制股票不计）"),
    ("total_turnover_cny", "REAL", "沪深京A股成交额合计，单位元"),
    ("source", "TEXT NOT NULL", "行情快照来源"),
    ("fetched_at", "TEXT NOT NULL", "落库时间"),
)
FUTURES_SPOT = {
    "IF": ("沪深300", "index_hs300"),
    "IC": ("中证500", "index_zz500"),
    "IH": ("上证50", "index_sz50"),
    "IM": ("中证1000", "index_zz1000"),
}
INDEX_TABLES = {
    "000985": "index_zzqz", "000001": "index_szzs", "399006": "index_cyb",
    "399001": "index_szcz",
    "000688": "index_kc50", "000016": "index_sz50", "000300": "index_hs300",
    "000905": "index_zz500", "000852": "index_zz1000",
    "932000": "index_zz2000",
}


def _connect(state_dir: Path) -> sqlite3.Connection:
    path = state_dir / DATABASE_NAME
    if not path.exists():
        raise DataUnavailable(f"本地库不存在：{path}")
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    connection.row_factory = sqlite3.Row
    return connection


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone() is not None


def _series(
    connection: sqlite3.Connection, sql: str, params: tuple = ()
) -> list[tuple[date, float]]:
    return [
        (date.fromisoformat(row[0]), float(row[1]))
        for row in connection.execute(sql, params)
        if row[0] and row[1] is not None
    ]


def _asof(points: list[tuple[date, float]], day: date) -> float | None:
    """Latest value on or before ``day`` (points sorted by date)."""
    index = bisect_right([point[0] for point in points], day) - 1
    return points[index][1] if index >= 0 else None


def _percentile(values: list[float], latest: float) -> float:
    return 100.0 * sum(value <= latest for value in values) / len(values)


def _years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # Feb 29
        return day.replace(year=day.year - years, day=28)


def _analysis(
    title: str,
    markdown: str,
    primary: tuple[str, str, list[tuple[date, float]]],
    secondary: tuple[str, str, list[tuple[date, float]]] | None = None,
    levels: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    def pack(item: tuple[str, str, list[tuple[date, float]]]) -> dict[str, Any]:
        label, unit, points = item
        return {
            "label": label,
            "unit": unit,
            "points": [
                {"date": day.isoformat(), "value": value}
                for day, value in points
            ],
        }

    result: dict[str, Any] = {
        "title": title, "markdown": markdown, "primary": pack(primary),
    }
    if secondary is not None:
        result["secondary"] = pack(secondary)
    if levels:
        result["levels"] = levels
    return result


def _unavailable(title: str, error: Exception) -> dict[str, Any]:
    return {
        "title": title,
        "markdown": f"# {title}\n\n数据暂无（{error}）。",
        "unavailable_reason": str(error),
    }


# -- breadth persistence ---------------------------------------------------

def store_breadth(
    state_dir: Path, report: dict[str, Any], now: datetime | None = None
) -> dict[str, Any]:
    """Store today's breadth cross-section; it cannot be backfilled."""
    metrics = report["metrics"]
    limits = report.get("closing_limits") or {}
    row = {
        "trade_date": report["trade_date"],
        "listed_count": metrics.get("listed_in_snapshot"),
        "traded_count": metrics.get("traded"),
        "advancing": metrics.get("advancing"),
        "declining": metrics.get("declining"),
        "unchanged": metrics.get("unchanged"),
        "median_return_pct": metrics.get("median_return_pct"),
        "limit_up": limits.get("up"),
        "limit_down": limits.get("down"),
        "total_turnover_cny": metrics.get("total_turnover_cny"),
        "source": report.get("market_source") or "",
        "fetched_at": (now or datetime.now(SHANGHAI)).isoformat(
            timespec="seconds"),
    }
    database = ExchangeDatabase(state_dir / DATABASE_NAME)
    database.ensure_table(BREADTH_TABLE, BREADTH_COLUMNS)
    database.upsert(BREADTH_TABLE, [row], ("trade_date",))
    return row


# -- module 2: valuation anchors from stored PE history ---------------------

def valuation_indices(
    connection: sqlite3.Connection,
    end: date,
    existing: list[dict[str, Any]],
    dividend_loader: Callable[[str, date], float | None] | None = None,
) -> list[dict[str, Any]]:
    """PE + trailing 5y/10y percentiles per VALUATION_INDICES, in order.

    Stored PE history wins; the service-collected row (online CSI /
    Legulegu) is the fallback.  Shenzhen Component PE history is the
    Legulegu daily series stored by ``index-valuation``; when that is
    absent, the CNI snapshot table supplies the current PE only and
    percentiles stay blank until roughly a year of snapshots has
    accumulated.  Dividend yield is the current CSI observation only
    (no stored history), blank when unavailable.
    """
    by_code = {row.get("code"): row for row in existing}
    rows = []
    for code, name in VALUATION_INDICES.items():
        row: dict[str, Any] = {
            "code": code, "name": name, "pe_ttm": None, "pe_date": None,
            "pe_percentile_5y": None, "pe_percentile_10y": None,
            "pe_history_start": None, "pe_history_observations": 0,
            "dividend_yield_pct": None, "dividend_date": None,
        }
        points: list[tuple[date, float]] = []
        if _table_exists(connection, "index_valuation_daily"):
            points = _series(
                connection,
                "SELECT trade_date, pe_ttm FROM index_valuation_daily "
                "WHERE index_code = ? AND trade_date <= ? AND pe_ttm > 0 "
                "ORDER BY trade_date",
                (code, end.isoformat()),
            )
        table = INDEX_TABLES.get(code)
        if not points and table and _table_exists(connection, table):
            points = _series(
                connection,
                f"SELECT trade_date, pe_ttm FROM {table} "
                "WHERE trade_date <= ? AND pe_ttm > 0 ORDER BY trade_date",
                (end.isoformat(),),
            )
        snapshot_only = False
        if not points and _table_exists(
                connection, "cni_index_valuation_daily"):
            points = _series(
                connection,
                "SELECT trade_date, pe_ttm FROM cni_index_valuation_daily "
                "WHERE index_code = ? AND trade_date <= ? AND pe_ttm > 0 "
                "ORDER BY trade_date",
                (code, end.isoformat()),
            )
            snapshot_only = bool(points)
        if points:
            latest_day, latest = points[-1]
            row.update(
                pe_ttm=latest, pe_date=latest_day.isoformat(),
                pe_history_start=points[0][0].isoformat(),
                pe_history_observations=len(points),
            )
            for years, key in ((5, "pe_percentile_5y"),
                               (10, "pe_percentile_10y")):
                cutoff = _years_before(latest_day, years)
                sample = [v for d, v in points if cutoff <= d < latest_day]
                # CNI publishes only the latest session, so a percentile
                # over a handful of accumulated snapshots would mislead.
                if sample and not (snapshot_only and len(sample) < 250):
                    row[key] = _percentile(sample, latest)
        fallback = by_code.get(code) or {}
        if row["pe_ttm"] is None and fallback.get("pe_ttm") is not None:
            row.update(
                pe_ttm=fallback["pe_ttm"], pe_date=fallback.get("pe_date"),
                pe_percentile_5y=fallback.get("pe_percentile_5y"),
                pe_percentile_10y=fallback.get("pe_percentile_10y"),
                pe_history_start=fallback.get("pe_history_start"),
                pe_history_observations=fallback.get(
                    "pe_history_observations", 0),
            )
        if fallback.get("dividend_yield_pct") is not None:
            row["dividend_yield_pct"] = fallback["dividend_yield_pct"]
            row["dividend_date"] = fallback.get("dividend_date")
        elif dividend_loader is not None and code not in ("399006", "399001"):
            for day in (end, end - timedelta(days=1)):
                try:
                    value = dividend_loader(code, day)
                except Exception as error:  # dividend is optional ("如有")
                    LOG.warning("Dividend yield unavailable for %s: %s",
                                code, error)
                    break
                if value is not None:
                    row["dividend_yield_pct"] = value
                    row["dividend_date"] = day.isoformat()
                    break
        rows.append(row)
    return rows


# -- module 3: equity-bond spread (ERP) --------------------------------------

def erp_analysis(connection: sqlite3.Connection, end: date) -> dict[str, Any]:
    pe_points: list[tuple[date, float]] = []
    if _table_exists(connection, "index_valuation_daily"):
        pe_points = _series(
            connection,
            "SELECT trade_date, pe_ttm FROM index_valuation_daily "
            "WHERE index_code = '000300' AND trade_date <= ? AND pe_ttm > 0 "
            "ORDER BY trade_date",
            (end.isoformat(),),
        )
    if not pe_points:
        pe_points = _series(
            connection,
            "SELECT trade_date, pe_ttm FROM index_hs300 "
            "WHERE trade_date <= ? AND pe_ttm > 0 ORDER BY trade_date",
            (end.isoformat(),),
        )
    yields = _series(
        connection,
        "SELECT trade_date, yield_pct FROM cn_treasury_10y "
        "WHERE trade_date <= ? AND yield_pct IS NOT NULL ORDER BY trade_date",
        (end.isoformat(),),
    )
    sse = dict(_series(
        connection,
        "SELECT trade_date, close FROM index_szzs "
        "WHERE trade_date <= ? AND close > 0 ORDER BY trade_date",
        (end.isoformat(),),
    ))
    points = []
    for day, pe in pe_points:
        bond = _asof(yields, day)
        if bond is None or day not in sse:
            continue
        points.append((day, 100.0 / pe - bond, pe, bond, sse[day]))
    if len(points) < 60:
        raise DataUnavailable("沪深300 PE、中国10年国债与上证指数共同历史不足")
    cutoff = _years_before(points[-1][0], 5)
    window = [point for point in points if point[0] >= cutoff]
    latest = window[-1]
    spreads = [point[1] for point in window]
    middle = median(spreads)
    rank = _percentile(spreads[:-1], latest[1]) if len(spreads) > 1 else None
    markdown = (
        f"# {ERP_TITLE}\n\n"
        f"股债性价比 = 沪深300盈利收益率（100 ÷ 滚动市盈率）− 中国10年期国债收益率。"
        f"截至 **{latest[0]}**，沪深300市盈率 **{latest[2]:.2f} 倍**，"
        f"盈利收益率 **{100.0 / latest[2]:.2f}%**；中国10年期国债收益率 "
        f"**{latest[3]:.2f}%**，两者相差 **{latest[1]:.2f} 个百分点**，"
        f"位于近5年 **{rank:.1f}% 分位**（近5年中位数 {middle:.2f} 个百分点）。"
        "差值越大，股票相对债券越便宜；差值越小甚至为负，债券的确定性收益"
        "相对股票越有吸引力。\n\n"
        f"图：{window[0][0]} 至 {latest[0]}，蓝线为股债性价比（左轴，百分点），"
        "橙线为上证指数收盘点位（右轴），虚线为近5年中位数。"
        "市盈率取本地库中证指数官方滚动市盈率，国债收益率取中债10年期到期收益率。"
    )
    return _analysis(
        ERP_TITLE, markdown,
        ("股债性价比", "百分点", [(p[0], p[1]) for p in window]),
        ("上证指数", "点", [(p[0], p[4]) for p in window]),
        levels=[{"label": "近5年中位数", "value": middle}],
    )


# -- module 5: margin balance / circulating market cap ------------------------

def margin_analysis(connection: sqlite3.Connection, end: date) -> dict[str, Any]:
    caps = _series(
        connection,
        "SELECT trade_date, total_float_cap FROM a_share_market_daily "
        "WHERE trade_date <= ? AND total_float_cap > 0 ORDER BY trade_date",
        (end.isoformat(),),
    )
    balances = {}
    for exchange, table in (("沪市", "sse_margin_summary"),
                            ("深市", "szse_margin_summary"),
                            ("北交所", "bse_margin_summary")):
        if _table_exists(connection, table):
            balances[exchange] = _series(
                connection,
                f"SELECT trade_date, margin_balance FROM {table} "
                "WHERE trade_date <= ? AND margin_balance > 0 "
                "ORDER BY trade_date",
                (end.isoformat(),),
            )
    sse = dict(_series(
        connection,
        "SELECT trade_date, close FROM index_szzs "
        "WHERE trade_date <= ? AND close > 0 ORDER BY trade_date",
        (end.isoformat(),),
    ))
    points = []
    for day, cap in caps:
        total = 0.0
        used = []
        for exchange, series in balances.items():
            value = _asof(series, day)
            # Margin balances publish with a lag; accept the latest
            # observation within a week, otherwise the day is skipped.
            latest_day = max(
                (d for d, _v in series if d <= day), default=None)
            if value is None or latest_day is None:
                continue
            if (day - latest_day).days > 7:
                continue
            total += value
            used.append(exchange)
        if total <= 0 or "沪市" not in used or "深市" not in used:
            continue
        if day not in sse:
            continue
        points.append((day, total / cap * 100.0, total, cap, sse[day],
                       "+".join(used)))
    if len(points) < 60:
        raise DataUnavailable("两融余额与流通市值共同历史不足")
    cutoff = _years_before(points[-1][0], 5)
    window = [point for point in points if point[0] >= cutoff]
    latest = window[-1]
    ratios = [point[1] for point in window]
    rank = _percentile(ratios[:-1], latest[1]) if len(ratios) > 1 else None
    markdown = (
        f"# {MARGIN_TITLE}\n\n"
        f"截至 **{latest[0]}**，两融余额 **{latest[2] / 1e12:.2f} 万亿元**，"
        f"A股总流通市值 **{latest[3] / 1e12:.2f} 万亿元**，占比 "
        f"**{latest[1]:.2f}%**，位于近5年 **{rank:.1f}% 分位**。\n\n"
        f"图：{window[0][0]} 至 {latest[0]}，蓝线为两融余额占A股总流通市值比例"
        "（左轴，%），橙线为上证指数收盘点位（右轴）。"
        "两融余额为沪市+深市（北交所两融自2023年2月起公布，公布后一并计入，"
        "此前只含沪深两市），取各交易所截至当日最近公布值；"
        "流通市值为沪深京A股合计。两融数据公布通常滞后1个交易日。"
    )
    return _analysis(
        MARGIN_TITLE, markdown,
        ("两融占比", "%", [(p[0], p[1]) for p in window]),
        ("上证指数", "点", [(p[0], p[4]) for p in window]),
    )


# -- module 6: futures basis ---------------------------------------------------

def futures_basis(
    connection: sqlite3.Connection, end: date
) -> dict[str, Any]:
    if not _table_exists(connection, "cffex_futures_daily"):
        raise DataUnavailable("本地库没有股指期货表")
    rows = []
    for contract, (index_name, table) in FUTURES_SPOT.items():
        row = connection.execute(
            "SELECT trade_date, close, index_close, basis, basis_pct "
            "FROM cffex_futures_daily WHERE contract_code = ? "
            "AND trade_date <= ? AND close > 0 "
            "ORDER BY trade_date DESC LIMIT 1",
            (contract, end.isoformat()),
        ).fetchone()
        if row is None:
            continue
        spot = row["index_close"]
        if spot is None and _table_exists(connection, table):
            found = connection.execute(
                f"SELECT close FROM {table} WHERE trade_date = ?",
                (row["trade_date"],),
            ).fetchone()
            spot = found[0] if found else None
        basis = row["basis"]
        if basis is None and spot:
            basis = row["close"] - spot
        basis_pct = row["basis_pct"]
        if basis_pct is None and basis is not None and spot:
            basis_pct = basis / spot * 100.0
        rows.append({
            "contract": contract, "index_name": index_name,
            "trade_date": row["trade_date"], "close": row["close"],
            "index_close": spot, "basis": basis, "basis_pct": basis_pct,
        })
    if not rows:
        raise DataUnavailable("股指期货主力连续合约暂无数据")
    dated = [row for row in rows if row["basis_pct"] is not None]
    if dated:
        deepest = min(dated, key=lambda row: row["basis_pct"])
        if deepest["basis_pct"] < -0.5:
            note = (
                f"四个品种里{deepest['contract']}（{deepest['index_name']}）贴水最深，"
                f"基差率 {deepest['basis_pct']:.2f}%，说明对冲和谨慎情绪偏浓；"
                "贴水收窄通常意味着这份谨慎在缓解。"
            )
        elif deepest["basis_pct"] > 0.2:
            note = "四个品种整体升水，期货价格高于现货指数，短线情绪偏积极。"
        else:
            note = "四个品种基差率都在零附近，期货与现货定价基本一致，情绪中性。"
    else:
        note = "现货指数收盘尚未落库，基差暂缺，期货收盘价先行展示。"
    return {"rows": rows, "note": note}


# -- module 7: copper-oil ratio -------------------------------------------------

def copper_oil_analysis(
    connection: sqlite3.Connection, end: date
) -> dict[str, Any]:
    copper = dict(_series(
        connection,
        "SELECT trade_date, close FROM commodity_daily "
        "WHERE series_code = 'LME_CU_CASH' AND trade_date <= ? AND close > 0 "
        "ORDER BY trade_date",
        (end.isoformat(),),
    ))
    oil = dict(_series(
        connection,
        "SELECT trade_date, close FROM commodity_daily "
        "WHERE series_code = 'BRENT' AND trade_date <= ? AND close > 0 "
        "ORDER BY trade_date",
        (end.isoformat(),),
    ))
    hs300 = dict(_series(
        connection,
        "SELECT trade_date, close FROM index_hs300 "
        "WHERE trade_date <= ? AND close > 0 ORDER BY trade_date",
        (end.isoformat(),),
    ))
    days = sorted(set(copper) & set(oil) & set(hs300))
    if len(days) < 60:
        raise DataUnavailable("LME铜、布伦特原油与沪深300共同历史不足")
    cutoff = _years_before(days[-1], 5)
    window = [day for day in days if day >= cutoff]
    ratios = [(day, copper[day] / oil[day]) for day in window]
    latest_day, latest = ratios[-1]
    values = [value for _day, value in ratios]
    rank = _percentile(values[:-1], latest) if len(values) > 1 else None
    markdown = (
        f"# {COPPER_OIL_TITLE}\n\n"
        f"铜油比 = LME铜现货结算价（美元/吨）÷ 布伦特原油连续合约（美元/桶）。"
        f"铜更贴近工业需求，油更贴近成本和通胀压力，比值往上走通常意味着"
        f"增长预期相对成本更强。截至 **{latest_day}**，铜油比为 **{latest:.2f}**，"
        f"位于近5年 **{rank:.1f}% 分位**（近5年中位数 {median(values):.2f}），"
        f"同日沪深300收于 **{hs300[latest_day]:.2f} 点**。\n\n"
        f"图：{window[0]} 至 {latest_day}，蓝线为沪深300收盘点位（左轴），"
        "橙线为铜油比（右轴），只取三者都有数据的共同交易日。"
    )
    return _analysis(
        COPPER_OIL_TITLE, markdown,
        ("沪深300", "点", [(day, hs300[day]) for day in window]),
        ("铜油比", "", ratios),
    )


def build_daily_modules(
    state_dir: Path,
    end: date,
    valuation: dict[str, Any] | None = None,
    dividend_loader: Callable[[str, date], float | None] | None = None,
) -> dict[str, Any]:
    """Compute report modules 2/3/5/6/7; each degrades independently."""
    modules: dict[str, Any] = {}
    try:
        connection = _connect(state_dir)
    except DataUnavailable as error:
        for key, title in (("erp", ERP_TITLE), ("margin", MARGIN_TITLE),
                           ("copper_oil", COPPER_OIL_TITLE)):
            modules[key] = _unavailable(title, error)
        modules["futures_basis"] = {"rows": [], "note": f"数据暂无（{error}）。"}
        return modules
    with connection:
        existing = (valuation or {}).get("indices") or []
        try:
            modules["valuation_indices"] = valuation_indices(
                connection, end, existing, dividend_loader)
        except Exception as error:
            LOG.warning("Valuation anchors from database failed: %s", error)
        for key, title, build in (
            ("erp", ERP_TITLE, erp_analysis),
            ("margin", MARGIN_TITLE, margin_analysis),
            ("copper_oil", COPPER_OIL_TITLE, copper_oil_analysis),
        ):
            try:
                modules[key] = build(connection, end)
            except Exception as error:
                LOG.warning("%s unavailable: %s", title, error)
                modules[key] = _unavailable(title, error)
        try:
            modules["futures_basis"] = futures_basis(connection, end)
        except Exception as error:
            LOG.warning("Futures basis unavailable: %s", error)
            modules["futures_basis"] = {
                "rows": [], "note": f"数据暂无（{error}）。"}
    return modules
