"""同花顺 market 接口指数估值，与 F10 简况严格分表保存。

本模块只维护 ``market_table`` 及其目录字段，不写 F10 的
``ths_code`` / ``market_id`` / ``table_name``。展示层优先使用本表数据。
"""

import json
import logging
import math
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta
from typing import Any

from ..models import SHANGHAI, DataUnavailable
from ..providers import Requests
from .database import ExchangeDatabase
from .ths_valuation import CATALOG_COLUMNS, CATALOG_TABLE

LOG = logging.getLogger(__name__)
BASE = "https://fund.10jqka.com.cn/hqapi/marketEvaluate/"
HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded",
    "Referer": "https://fund.10jqka.com.cn/",
}
COLUMNS = (
    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "本市场交易日期"),
    ("pe", "REAL", "同花顺基金估值 PE，单位倍，保留负值"),
    ("pb", "REAL", "同花顺基金估值 PB，单位倍"),
)


def market_table(fund_code: str) -> str:
    if not isinstance(fund_code, str) or not re.fullmatch(
        r"[A-Z0-9]+\.(SH|SZ|CSI|GI)", fund_code
    ):
        raise DataUnavailable(f"无法识别同花顺基金估值代码 {fund_code!r}")
    return "me_" + fund_code.lower().replace(".", "_") + "_daily"


def prepare_catalog(database: ExchangeDatabase) -> None:
    """Create the shared catalog and clear legacy market-as-F10 aliases."""
    database.ensure_table(CATALOG_TABLE, CATALOG_COLUMNS)
    with database.connect() as db:
        db.execute(
            f"""
            UPDATE {CATALOG_TABLE}
            SET table_name = '', ths_code = '', market_id = ''
            WHERE market_table IS NOT NULL AND market_table != ''
              AND table_name = market_table
            """
        )


def _request(transport: Requests, action: str, fields: dict[str, str]) -> dict:
    try:
        response = transport.post_form("ths", BASE + action, fields, HEADERS)
        payload = response.json()
    except ValueError as error:
        raise DataUnavailable(f"同花顺 {action} 返回非 JSON 内容") from error
    if (not isinstance(payload, dict) or payload.get("status_code") != 0
            or not isinstance(payload.get("data"), dict)):
        raise DataUnavailable(f"同花顺 {action} 请求异常 {fields}")
    return payload["data"]


def _sessions(database: ExchangeDatabase, end: date, moment: datetime) -> dict:
    # 接口包含周末和节假日的延用值，港股休市日也可能发生估值变化。
    path = database.path.with_name("exchange.sqlite3")
    result = {}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for market, table, close in (("cn", "index_szzs", time(15, 5)),
                                         ("hk", "index_hsi", time(16, 15))):
                cutoff = moment.date()
                if moment.time() < close:
                    cutoff -= timedelta(days=1)
                result[market] = {
                    day for day, in db.execute(
                        f"SELECT trade_date FROM {table} WHERE trade_date <= ? "
                        "AND (volume IS NULL OR volume > 0)", (min(end, cutoff).isoformat(),)
                    )
                }
    except sqlite3.Error as error:
        raise DataUnavailable("请先抓取指数日线，估值需要沪港交易日历") from error
    return result


def _series(detail: dict, key: str, days: set[str]) -> dict[str, float]:
    points = detail.get(key + "historyList")
    label = f"{detail['fundCode']} {key.upper()}"
    if not isinstance(points, list) or not points:
        raise DataUnavailable(f"{label} 历史为空")
    values = {}
    for item in points:
        try:
            day = date.fromisoformat(item["date"]).isoformat()
            if day not in days:
                continue
            value = float(item["value"])
        except (KeyError, ValueError, TypeError) as error:
            raise DataUnavailable(f"{label} 历史记录无效 {item}") from error
        if not math.isfinite(value) or (day in values and values[day] != value):
            raise DataUnavailable(f"{label} {day} 数值异常或冲突")
        values[day] = value
    return values


def _unchanged(db: sqlite3.Connection, table: str, item: dict, days: set[str]) -> bool:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (table,)).fetchone():
        return False
    latest = db.execute(
        f"SELECT trade_date, pe, pb FROM {table} ORDER BY trade_date DESC LIMIT 1"
    ).fetchone()
    if not latest or latest[0] != max(days):
        return False
    first, count = db.execute(
        f"SELECT MIN(trade_date), COUNT(*) FROM {table}"
    ).fetchone()
    if count != sum(day >= first for day in days):
        return False
    try:
        return (latest[1], latest[2]) == (float(item["pe"]), float(item["pb"]))
    except (KeyError, TypeError, ValueError):
        return False


def ingest_ths_market(
    database: ExchangeDatabase, transport: Requests, end: date,
    refresh: bool = False, now: datetime | None = None,
) -> dict[str, Any]:
    moment = now or datetime.now(SHANGHAI)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=SHANGHAI)
    moment = moment.astimezone(SHANGHAI)
    prepare_catalog(database)
    sessions = _sessions(database, end, moment)
    items = _request(transport, "queryAll", {}).get("allMeList")
    if not isinstance(items, list) or not items:
        raise DataUnavailable("同花顺基金估值目录为空")
    catalog = {}
    pending = {}
    with database.connect() as db:
        for number, item in enumerate(items, 1):
            if not isinstance(item, dict) or not all(item.get(k) for k in (
                "fundCode", "name", "type", "thscodeHq", "marketid"
            )) or item.get("applyArea") not in ("PE", "PB"):
                raise DataUnavailable(f"同花顺基金估值目录第 {number} 项无效")
            fund = item["fundCode"]
            table = market_table(fund)
            code = fund.split(".")[0]
            if code in catalog:
                raise DataUnavailable(f"指数代码重复 {fund}")
            catalog[code] = item
            if fund.endswith(".GI") and str(item["marketid"]) != "88":
                raise DataUnavailable(f"尚未配置 {fund} 的交易日历")
            days = sessions["hk" if fund.endswith(".GI") else "cn"]
            if not days:
                raise DataUnavailable(f"{fund} 无可用交易日")
            if not refresh and _unchanged(db, table, item, days):
                continue
            LOG.info("同花顺基金估值 %s/%s %s %s", number, len(items), fund, item["name"])
            detail = _request(transport, "queryDetail", {"marketEvaluateID": fund})
            if detail.get("fundCode") != fund:
                raise DataUnavailable(f"{fund} 详情代码不匹配")
            pe = _series(detail, "pe", days)
            pb = _series(detail, "pb", days)
            pending[table] = [
                (day, pe.get(day), pb.get(day)) for day in sorted(pe.keys() | pb.keys())
            ]
            if not pending[table]:
                LOG.warning("%s 截至 %s 没有可入库历史", fund, end)

    for table in pending:
        database.ensure_table(table, COLUMNS)
    written = count = 0
    starts, stops = [], []
    with database.connect() as db:
        for code, item in catalog.items():
            fund = item["fundCode"]
            table = market_table(fund)
            # 原有简况索引的名称、代码和表名由 ths-valuation 维护。
            db.execute(f"""
                INSERT INTO {CATALOG_TABLE}
                    (index_code, index_name, ths_code, market_id, table_name,
                     fund_code, market_table, category, main_metric, market_metadata,
                     market_updated_at)
                VALUES (?, ?, '', '', '', ?, ?, ?, ?, ?, ?)
                ON CONFLICT(index_code) DO UPDATE SET
                    fund_code=excluded.fund_code, market_table=excluded.market_table,
                    category=excluded.category, main_metric=excluded.main_metric,
                    market_metadata=excluded.market_metadata,
                    market_updated_at=excluded.market_updated_at
            """, (code, item["name"],
                  fund, table, item["type"], item["applyArea"],
                  json.dumps(item, ensure_ascii=False), moment.isoformat(timespec="seconds")))
            if table in pending:
                sql = f"""INSERT INTO {table} (trade_date, pe, pb) VALUES (?, ?, ?)
                    ON CONFLICT(trade_date) DO UPDATE SET
                    pe=COALESCE(excluded.pe, pe), pb=COALESCE(excluded.pb, pb)"""
                if not refresh:
                    sql += """ WHERE (excluded.pe IS NOT NULL AND pe IS NOT excluded.pe)
                               OR (excluded.pb IS NOT NULL AND pb IS NOT excluded.pb)"""
                written += db.executemany(sql, pending[table]).rowcount
            start, stop, size = db.execute(
                f"SELECT MIN(trade_date), MAX(trade_date), COUNT(*) FROM {table}"
            ).fetchone()
            if size:
                starts.append(start)
                stops.append(stop)
                count += size
        if not count:
            raise DataUnavailable("未获取到同花顺基金估值交易日记录")
    return {"dataset": "ths-market", "database": str(database.path),
            "table": f"{CATALOG_TABLE} ({len(items)} 个指数)",
            "start": min(starts), "end": max(stops), "rows": count, "upserted": written}
