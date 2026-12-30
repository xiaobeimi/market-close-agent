"""Local self-media workbench: publishing pipeline, data center, valuation board.

Runs a small stdlib HTTP server on localhost. All state lives in the
project's exchange.sqlite3 (workbench_* tables, Chinese column comments).
The valuation board can recompute PE/PB percentiles from the index tables
already stored in the same database, and the catch-up button triggers the
recent-data ingest (ingest.catchup.catch_up_recent) in a background thread,
and the daily-report button runs the closing report (cli ``daily``, which
catches up recent data first) the same way, then deletes superseded
daily-report files so only the latest report remains.
"""

import io
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import data_center, publishing, tech_article, tech_radar, wechat
from .ingest.database import ExchangeDatabase
from .ingest.health import check_end, check_recent
from .ingest.registry import BY_NAME, CATALOG, DATABASE_NAME
from .ingest.global_major_valuation import CATALOG_TABLE as GLOBAL_VALUATION_CATALOG
from .ingest.ths_market import market_table
from .ingest.ths_valuation import CATALOG_TABLE, DATABASE_NAME as THS_DATABASE
from .logging_setup import setup_workbench_logging
from .models import DataUnavailable
from .valuation_article import render_valuation_article
from .workbench_page import PAGE

LOG = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")

# Console tasks: every daily operation is a button, no terminal needed.
# (id, label, group, cli argv after --state-dir, latest-report glob)
REPORT_TASKS = [
    ("morning", "生成晨报（全球市场与ETF）", ["morning"], "morning-*.html"),
    ("huijin", "生成汇金ETF持仓估算", ["huijin"], "huijin-*.html"),
    ("buffett", "生成巴菲特指数专题", ["buffett"], "buffett-*.html"),
    ("futures", "生成股指期货持仓报告", ["futures"], "futures-*.html"),
    ("leverage", "生成晚间期货与杠杆报告", ["leverage"], "leverage-*.html"),
    ("industry-momentum", "生成行业动量排名", ["industry-momentum"],
     "industry-momentum-*.html"),
    ("market-analysis", "生成市场分析图表（全部）",
     ["market-analysis", "--chart", "all"], "market-analysis-*.md"),
    ("volume", "生成成交量图（全市场缓存）", ["volume"], "volume-*.png"),
]
INGEST_DATASETS = [(item.name, item.label) for item in CATALOG]
# First-time full history load, in dependency order.
FULL_HISTORY_STEPS = [
    ["ingest", "indices", "--refresh"],
    ["ingest", "index-valuation", "--refresh"],
    ["ingest", "index-pb"],
    ["ingest", "ths-valuation", "--refresh"],
    ["ingest", "global-major-valuation", "--refresh"],
    ["ingest", "cni-valuation"],
    ["ingest", "market-calendar"],
    ["ingest", "ths-market", "--refresh"],
]

# index code -> daily index table holding pe_ttm in this database
PE_TABLES = {
    "000001": "index_szzs",
    "000016": "index_sz50",
    "000300": "index_hs300",
    "000688": "index_kc50",
    "000852": "index_zz1000",
    "000905": "index_zz500",
    "000985": "index_zzqz",
    "932000": "index_zz2000",
    "399006": "index_cyb",
    "HSI": "index_hsi",
    "NDX": "index_ndx",
    "SPX": "index_spx",
}

# Valuation board universe: (section, name, code, main metric).
# The list lives in code; rows without a stored history stay empty
# until a data source is wired in. Reference for index choice:
# Danjuan value center (names/codes only, values computed locally).
VALUATION_UNIVERSE = [
    # A-share core broad indices: fixed display order (not percentile).
    ("A股核心宽基", "中证全指", "000985", "PE"),
    ("A股核心宽基", "上证指数", "000001", "PE"),
    ("A股核心宽基", "创业板指数", "399006", "PE"),
    ("A股核心宽基", "深证成指", "399001", "PE"),
    ("A股核心宽基", "科创50", "000688", "PE"),
    ("A股核心宽基", "上证50", "000016", "PE"),
    ("A股核心宽基", "沪深300", "000300", "PE"),
    ("A股核心宽基", "中证500", "000905", "PE"),
    ("A股核心宽基", "中证1000", "000852", "PE"),
    ("A股核心宽基", "中证2000", "932000", "PE"),
    ("全球市场主要宽基", "标普500", "SPX", "PE"),
    ("全球市场主要宽基", "纳斯达克100", "NDX", "PE"),
    ("全球市场主要宽基", "恒生指数", "HSI", "PB"),
    ("全球市场主要宽基", "恒生科技", "HSTECH", "PE"),
    ("全球市场主要宽基", "日经225", "N225", "PE"),
    ("全球市场主要宽基", "韩国KOSPI", "KS11", "PE"),
    ("全球市场主要宽基", "MSCI印度", "935600", "PE"),
    ("红利", "中证红利", "000922", "PE"),
    ("红利", "红利低波", "H30269", "PE"),
    ("红利", "上证红利", "000015", "PE"),
    ("红利", "300红利低波", "930740", "PE"),
    ("行业指数", "中证银行", "399986", "PB"),
    ("行业指数", "证券公司", "399975", "PB"),
    ("行业指数", "中证煤炭", "399998", "PB"),
    ("行业指数", "中证白酒", "399997", "PE"),
    ("行业指数", "中证医疗", "399989", "PE"),
    ("行业指数", "中证电子", "930652", "PE"),
    ("行业指数", "中证传媒", "399971", "PE"),
    ("行业指数", "中证军工", "399967", "PE"),
    ("行业指数", "中证环保", "000827", "PE"),
    ("行业指数", "主要消费", "000932", "PE"),
]

TABLES: dict[str, list[tuple[str, str, str]]] = {
    "workbench_item": [
        ("id", "INTEGER PRIMARY KEY AUTOINCREMENT", "选题编号"),
        ("title", "TEXT NOT NULL", "选题或文章标题"),
        ("col", "TEXT NOT NULL DEFAULT ''", "栏目"),
        ("status", "TEXT NOT NULL DEFAULT '选题中'", "状态：选题中/写作中/待排版/待发布/已发布"),
        ("priority", "TEXT NOT NULL DEFAULT '中'", "优先级：高/中/低"),
        ("plan_date", "TEXT NOT NULL DEFAULT ''", "计划发布日期"),
        ("note", "TEXT NOT NULL DEFAULT ''", "备注"),
        ("deliver_html", "INTEGER NOT NULL DEFAULT 0", "内嵌HTML是否就绪"),
        ("deliver_copy", "INTEGER NOT NULL DEFAULT 0", "一键复制版是否就绪"),
        ("deliver_images", "INTEGER NOT NULL DEFAULT 0", "配图是否就绪"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''", "最后更新时间"),
        *publishing.ITEM_FIELDS,
    ],
    "workbench_cover": publishing.COVER_FIELDS,
    "workbench_tech": tech_article.ARTICLE_FIELDS,
    "workbench_delivery": wechat.DELIVERY_FIELDS,
    "workbench_asset": [
        ("id", "INTEGER PRIMARY KEY AUTOINCREMENT", "素材编号"),
        ("name", "TEXT NOT NULL", "素材名称"),
        ("origin", "TEXT NOT NULL DEFAULT ''", "媒体或账号名称"),
        ("kind", "TEXT NOT NULL DEFAULT ''", "类型：稿件/配图/数据/数据库"),
        ("location", "TEXT NOT NULL DEFAULT ''", "存放位置"),
        ("note", "TEXT NOT NULL DEFAULT ''", "备注"),
        ("ready", "INTEGER NOT NULL DEFAULT 0", "是否就绪"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''", "最后更新时间"),
    ],
    "workbench_indicator": [
        ("id", "INTEGER PRIMARY KEY AUTOINCREMENT", "指标编号"),
        ("name", "TEXT NOT NULL", "指标名称"),
        ("grp", "TEXT NOT NULL DEFAULT ''", "分组"),
        ("value", "TEXT NOT NULL DEFAULT ''", "当前值（原样保存）"),
        ("change_pct", "TEXT NOT NULL DEFAULT ''", "涨跌或变化"),
        ("data_date", "TEXT NOT NULL DEFAULT ''", "数据日期"),
        ("source", "TEXT NOT NULL DEFAULT ''", "来源"),
        ("extra", "TEXT NOT NULL DEFAULT ''", "补充说明"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''", "最后更新时间"),
    ],
    "workbench_valuation_row": [
        ("id", "INTEGER PRIMARY KEY AUTOINCREMENT", "估值行编号"),
        ("section", "TEXT NOT NULL DEFAULT ''", "板块"),
        ("name", "TEXT NOT NULL", "指数名称"),
        ("code", "TEXT NOT NULL DEFAULT ''", "指数代码"),
        ("metric", "TEXT NOT NULL DEFAULT 'PE'", "主观察指标：PE/PB"),
        ("current_value", "TEXT NOT NULL DEFAULT ''", "主指标当前值（原样保存）"),
        ("pct_5y", "REAL", "主指标近5年分位（百分比，空=无数据源）"),
        ("pct_10y", "REAL", "主指标近10年分位（百分比，空=无数据源）"),
        ("pe_value", "TEXT NOT NULL DEFAULT ''", "PE当前值"),
        ("pe_pct_5y", "REAL", "PE近5年分位（百分比）"),
        ("pe_pct_10y", "REAL", "PE近10年分位（百分比）"),
        ("pb_value", "TEXT NOT NULL DEFAULT ''", "PB当前值"),
        ("pb_pct_5y", "REAL", "PB近5年分位（百分比）"),
        ("pb_pct_10y", "REAL", "PB近10年分位（百分比）"),
        ("sample_start", "TEXT NOT NULL DEFAULT ''", "主指标样本起始日期"),
        ("data_date", "TEXT NOT NULL DEFAULT ''", "本行数据日期"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''", "最后更新时间"),
    ],
    "workbench_setting": [
        ("key", "TEXT PRIMARY KEY", "设置键"),
        ("value", "TEXT NOT NULL DEFAULT ''", "设置值"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''", "最后更新时间"),
    ],
}

SEED_JSON = r"""{"assets":[{"kind":"稿件","location":"your_files/铜油比与沪深300/","name":"铜油比与沪深300-公众号内嵌HTML.html","note":"给135编辑器导入用","ready":1},{"kind":"稿件","location":"your_files/铜油比与沪深300/","name":"铜油比与沪深300-可直接复制版.html","note":"浏览器打开一键复制全文，再粘贴到公众号后台","ready":1},{"kind":"配图","location":"your_files/铜油比与沪深300/","name":"铜油比配图 ×4","note":"图1真实历史数据、图2四象限、图3传导链条、图4领先月数相关","ready":1},{"kind":"数据","location":"your_files/铜油比与沪深300/","name":"铜油比与沪深300月度数据 2007-08~2026-11.csv","note":"232个月，COMEX铜换算美元/吨÷布伦特，月末值","ready":1},{"kind":"稿件","location":"your_files/ETF日报样刊/","name":"ETF日报样刊-20261225 两版HTML + 2图","note":"内嵌HTML版 + 可直接复制版","ready":1},{"kind":"数据","location":"your_files/中证1000估值分位回测/","name":"中证1000回测图 + 交易记录 + 净值分位序列.csv","note":"主策略5次交易","ready":1},{"kind":"稿件","location":"your_files/PE分位看几年/","name":"PE分位看几年 两版HTML + 3图","note":"内嵌HTML版 + 可直接复制版","ready":1}],"indicators":[{"change_pct":"0.00%","data_date":"2026-12-24收盘","extra":"年内 -15.1% · 52周位置约2–3%","grp":"A股宽基","name":"沪深300","source":"ETF日报样刊","value":"3929.50"},{"change_pct":"","data_date":"2026-12-24收盘","extra":"52周位置约2–3%","grp":"A股宽基","name":"创业板指","source":"ETF日报样刊","value":"—"},{"change_pct":"","data_date":"2026-12-24收盘","extra":"年内 +1.05%","grp":"A股宽基","name":"中证红利","source":"ETF日报样刊","value":"—"},{"change_pct":"","data_date":"2026-12-24","extra":"中证指数官网11-30估值按涨跌推算","grp":"估值与资金","name":"沪深300 PE（推算）","source":"中证指数官网","value":"约12.8倍"},{"change_pct":"","data_date":"2026-12-24","extra":"沪深300盈利收益率 − 10年期国债收益率","grp":"估值与资金","name":"股债性价比","source":"ETF日报样刊","value":"约6.3个百分点"},{"change_pct":"净买入约-89亿元","data_date":"2026-12-23","extra":"两融通常次日更新","grp":"估值与资金","name":"融资余额","source":"ETF日报样刊","value":"约2.19万亿元"},{"change_pct":"","data_date":"—","extra":"需连续落库才能算变化","grp":"估值与资金","name":"宽基ETF份额净申赎","source":"交易所份额","value":"待落库"},{"change_pct":"+0.71%","data_date":"2026-12-24提前收盘","extra":"52周位置约70%（样刊口径）","grp":"美股与环境","name":"标普500","source":"日报快照","value":"7430.93"},{"change_pct":"+0.63%","data_date":"2026-12-24提前收盘","extra":"","grp":"美股与环境","name":"纳斯达克综合","source":"日报快照","value":"25187.15"},{"change_pct":"+0.86%","data_date":"2026-12-24提前收盘","extra":"","grp":"美股与环境","name":"道琼斯","source":"日报快照","value":"50539.15"},{"change_pct":"","data_date":"2026-12-24","extra":"圣诞前回落到低位","grp":"美股与环境","name":"VIX恐慌指数","source":"日报快照","value":"14.82"},{"change_pct":"","data_date":"2026-12-24","extra":"站上5%","grp":"美股与环境","name":"10年期美债收益率","source":"日报快照","value":"5.03%"},{"change_pct":"","data_date":"2026-12-23","extra":"接近年内高位","grp":"美股与环境","name":"美元指数","source":"ETF日报样刊","value":"106.37"},{"change_pct":"","data_date":"2026-11月末","extra":"2025年末高位约204","grp":"美股与环境","name":"铜油比","source":"月度序列","value":"约126"},{"change_pct":"","data_date":"—","extra":"日报正式版每日落库","grp":"美股与环境","name":"美元兑人民币","source":"—","value":"待更新"}],"items":[{"column":"科普","deliver_copy":1,"deliver_html":1,"deliver_images":1,"note":"公众号稿已完成：内嵌HTML+可一键复制渲染版+4张图。铜油比232个月真实数据，同期相关约0.70、领先4个月约0.79。","plan_date":"","priority":"高","status":"待发布","title":"铜油比与沪深300（真实数据版）"},{"column":"ETF日报","deliver_copy":1,"deliver_html":1,"deliver_images":1,"note":"样刊已交付（A股截至12-24收盘、美股截至12-23收盘）。待确认版式与是否从收盘开始自动落库。","plan_date":"2026-12-25","priority":"高","status":"待发布","title":"ETF日报样刊 · 2026-12-25"},{"column":"回测","deliver_copy":0,"deliver_html":0,"deliver_images":1,"note":"回测已完成：主策略总收益-11.0% vs 买入持有-29.0%，最大回撤-50.1%。待写成公众号文章。","plan_date":"","priority":"高","status":"写作中","title":"中证1000 PE分位分批策略10年回测"},{"column":"回测","deliver_copy":0,"deliver_html":0,"deliver_images":0,"note":"同规则回测已完成（2026-12-26）：沪深300主策略+38.2%对买入持有+18.3%（平均仓位仅30%、价格指数不含股息）；中证500 +19.3%对+1.9%。待写成公众号文章。","plan_date":"","priority":"中","status":"写作中","title":"沪深300与中证500同规则回测对比"},{"column":"科普","deliver_copy":1,"deliver_html":1,"deliver_images":1,"note":"科普文已完成（2026-12-25）：内嵌HTML+可一键复制版+3张图。核心结论：数据全存、分位以近10年为主、近5年为辅、全历史只看极端位置，报分位必须同时报PE绝对值。","plan_date":"","priority":"中","status":"待发布","title":"PE分位到底看几年？看全历史，你可能永远觉得便宜"},{"column":"ETF日报","deliver_copy":0,"deliver_html":0,"deliver_images":0,"note":"待确认版式与自动落库生成日报。宽基ETF份额/涨跌家数事后补不全。","plan_date":"","priority":"高","status":"选题中","title":"ETF日报正式版（自动落库+每日生成）"}],"settings":{"cn10y":"1.54%","data_date":"2026-12-24","spread":"-3.49个百分点","us10y":"5.03%"},"valuation_rows":[{"code":"000300","current_value":"13.07倍","metric":"PE","name":"沪深300","pe_pct":47.6,"pe_value":"13.07倍","percentile":47.6,"section":"A股核心宽基"},{"code":"000905","current_value":"21.08倍","metric":"PE","name":"中证500","pe_pct":52,"pe_value":"21.08倍","percentile":52,"section":"A股核心宽基"},{"code":"000852","current_value":"24.50倍","metric":"PE","name":"中证1000","pe_pct":38.9,"pe_value":"24.50倍","percentile":38.9,"section":"A股核心宽基"},{"code":"000016","metric":"PE","name":"上证50","section":"A股核心宽基"},{"code":"399006","metric":"PE","name":"创业板指","section":"A股核心宽基"},{"code":"000688","metric":"PE","name":"科创50","section":"A股核心宽基"},{"code":"000985","metric":"PE","name":"中证全指","section":"A股核心宽基"},{"code":"SPX","metric":"PE","name":"标普500","section":"全球市场主要宽基"},{"code":"NDX","metric":"PE","name":"纳斯达克100","section":"全球市场主要宽基"},{"code":"HSI","metric":"PB","name":"恒生指数","section":"全球市场主要宽基"},{"code":"000922","metric":"DY","name":"中证红利","section":"红利策略与特色宽基"},{"code":"","metric":"DY","name":"红利低波","section":"红利策略与特色宽基"},{"code":"","metric":"DY","name":"上证红利","section":"红利策略与特色宽基"},{"code":"000510","metric":"PE","name":"中证A500","section":"板块宽基与策略指数"},{"code":"932000","metric":"PE","name":"中证2000","section":"板块宽基与策略指数"},{"code":"","metric":"PB","name":"中证银行","section":"主要行业"},{"code":"","metric":"PB","name":"中证医药","section":"主要行业"},{"code":"","metric":"PB","name":"中证消费","section":"主要行业"},{"code":"","metric":"PB","name":"半导体","section":"细分行业"},{"code":"","metric":"PS","name":"互联网","section":"细分行业"},{"code":"","metric":"PS","name":"信息技术","section":"细分行业"},{"code":"","metric":"PB","name":"中证煤炭","section":"周期与主题"},{"code":"","metric":"PB","name":"有色金属","section":"周期与主题"},{"code":"","metric":"PB","name":"中证钢铁","section":"周期与主题"}]}"""


def _now() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def _cli_error_message(error: BaseException, stderr_text: str = "") -> str:
    """Human-readable failure reason for the page.

    cli.main reports DataUnavailable etc. via argparse ``cli.exit(1,
    "错误：…")``, which prints the message to stderr and raises
    SystemExit(1) -- the code alone ("1") tells the user nothing, so
    prefer the captured stderr text, then a string SystemExit code,
    then the exception text.
    """
    text = (stderr_text or "").strip()
    if text:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        message = lines[-1] if lines else text
        return message.removeprefix("错误：").removeprefix("错误:").strip()
    code = getattr(error, "code", None)
    if isinstance(code, str) and code.strip():
        return code.strip().removeprefix("错误：").removeprefix("错误:").strip()
    message = str(error).strip()
    if message and message != str(code):
        return message
    return f"任务失败（退出码 {code}），详情见工作台日志"


class _LogStream(io.TextIOBase):
    """Capture CLI stdout/stderr and forward complete lines to the console log."""

    def __init__(self, append):
        super().__init__()
        self._append = append
        self._pending = ""
        self._chunks: list[str] = []

    def write(self, text: str) -> int:
        if not text:
            return 0
        self._chunks.append(text)
        self._pending += text
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            self._append(line)
        return len(text)

    def flush(self) -> None:
        if self._pending:
            self._append(self._pending)
            self._pending = ""

    def getvalue(self) -> str:
        return "".join(self._chunks)


class _TaskLogHandler(logging.Handler):
    """Copy task logging records into the workbench console log buffer."""

    def __init__(self, workbench: "Workbench", task_id: str):
        super().__init__()
        self.workbench = workbench
        self.task_id = task_id

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.workbench._append_task_log(self.task_id, self.format(record))
        except Exception:
            self.handleError(record)


class Workbench:
    """State and operations for the local workbench."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self._ths_cache = (None, {})
        self.db = ExchangeDatabase(state_dir / DATABASE_NAME)
        for table, columns in TABLES.items():
            self.db.ensure_table(table, columns)
        self._seed()
        self.catchup_state: dict[str, Any] = {"running": False, "result": None}
        self.daily_state: dict[str, Any] = {
            "running": False, "result": None,
            "latest": self._latest_daily_report(),
        }
        self._lock = threading.Lock()
        self.task_states: dict[str, dict[str, Any]] = {}
        self.host = "127.0.0.1"
        self.port = 8765

    # -- storage helpers -------------------------------------------------
    def _rows(self, table: str) -> list[dict[str, Any]]:
        with self.db.connect() as connection:
            return [dict(row) for row in connection.execute(
                f"SELECT * FROM {table} ORDER BY id")]

    def _seed(self) -> None:
        seed = json.loads(SEED_JSON)
        mapping = {
            "workbench_item": ("items", {
                "column": "col", "plan_date": "plan_date"}),
            "workbench_indicator": ("indicators", {}),
        }
        with self.db.connect() as connection:
            # Keep deleted articles deleted even when the last item is removed.
            if connection.execute(
                "SELECT 1 FROM sqlite_sequence WHERE name = 'workbench_item'"
            ).fetchone():
                mapping.pop("workbench_item")
            connection.execute(
                "UPDATE workbench_item SET report_date = plan_date "
                "WHERE report_date = '' AND col = '收盘日报' "
                "AND note LIKE '工作台日报页签自动生成%'"
            )
            for table, (key, renames) in mapping.items():
                count = connection.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if count:
                    continue
                columns = [name for name, _decl, _c in TABLES[table]
                           if name != "id"]
                for entry in seed[key]:
                    row = {renames.get(k, k): v for k, v in entry.items()}
                    row["updated_at"] = _now()
                    names = [c for c in columns if c in row]
                    connection.execute(
                        f"INSERT INTO {table} ({', '.join(names)}) "
                        f"VALUES ({', '.join('?' for _ in names)})",
                        [row[c] for c in names],
                    )
            self._sync_universe(connection)
            count = connection.execute(
                "SELECT COUNT(*) FROM workbench_setting").fetchone()[0]
            if not count:
                for key, value in seed["settings"].items():
                    connection.execute(
                        "INSERT INTO workbench_setting VALUES (?, ?, ?)",
                        (key, value, _now()))


    def _sync_universe(self, connection: sqlite3.Connection) -> None:
        """Make valuation rows match VALUATION_UNIVERSE exactly."""
        wanted = {(section, code) for section, _n, code, _m
                  in VALUATION_UNIVERSE}
        for row in connection.execute(
                "SELECT id, section, code FROM workbench_valuation_row"):
            if (row["section"], row["code"]) not in wanted:
                connection.execute(
                    "DELETE FROM workbench_valuation_row WHERE id = ?",
                    (row["id"],))
        for section, name, code, metric in VALUATION_UNIVERSE:
            existing = connection.execute(
                "SELECT id FROM workbench_valuation_row "
                "WHERE section = ? AND code = ?", (section, code)).fetchone()
            if existing:
                connection.execute(
                    "UPDATE workbench_valuation_row SET name = ?, metric = ? "
                    "WHERE id = ?", (name, metric, existing["id"]))
            else:
                connection.execute(
                    "INSERT INTO workbench_valuation_row "
                    "(section, name, code, metric, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (section, name, code, metric, _now()))

    def state(self) -> dict[str, Any]:
        with self.db.connect() as connection:
            items = publishing.articles(connection)
            by_id = {item["id"]: item for item in items}
            for row in connection.execute("SELECT id,slot FROM workbench_tech"):
                if row["id"] in by_id:
                    by_id[row["id"]]["slot"] = row["slot"]
            for row in connection.execute("SELECT * FROM workbench_delivery"):
                if row["id"] in by_id:
                    by_id[row["id"]]["delivery"] = dict(row)
            settings = {row["key"]: row["value"] for row in connection.execute(
                "SELECT key, value FROM workbench_setting")}
        original = [_apply_temperature(row) for row in self._valuation_rows()]
        ths = self._ths_rows()
        combined = [ths.get(row["code"], row) for row in original]
        known = {row["code"] for row in original}
        combined.extend(row for code, row in ths.items() if code not in known)
        return {
            "items": items,
            "wechat": wechat.info(self.state_dir),
            "today": _now()[:10],
            "assets": self._rows("workbench_asset"),
            "indicators": self._rows("workbench_indicator"),
            "valuation_rows": combined,
            "original_valuation_rows": original,
            "settings": settings,
            "catchup": self.catchup_state,
            "daily": {**self.daily_state, "latest": self._latest_daily_report()},
            "tasks": self._task_catalog(),
            "busy": self._busy(),
        }

    def radar(self, refresh=False):
        path = self.state_dir / "tech/latest.json"
        with self.db.connect() as conn:
            recent = tech_article.recent(conn, datetime.now(SHANGHAI))
        if refresh:
            return tech_radar.collect(self.state_dir, recent)
        if not path.exists():
            return {"items": [], "feeds": {}}
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        for item in snapshot["items"]:
            item["used"] = any(item["url"] == u or tech_radar.similar(item["title"], t)
                               for u, t in recent)
        return snapshot

    def _ths_rows(self) -> dict[str, dict]:
        """Read the declared display table: market first, F10 only as fallback."""
        path = self.state_dir / THS_DATABASE
        if not path.is_file():
            return {}
        stamp = path.stat().st_mtime_ns
        cached_stamp, cached = self._ths_cache
        if stamp == cached_stamp:
            return cached
        rows = {}
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                                     uri=True, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            columns = {r[1] for r in db.execute(f"PRAGMA table_info({CATALOG_TABLE})")}
            if "market_table" not in columns:
                return {}
            db.execute("BEGIN")
            for entry in db.execute(
                f"SELECT * FROM {CATALOG_TABLE} "
                "WHERE COALESCE(market_table, '') != '' "
                "OR COALESCE(table_name, '') != '' "
                "ORDER BY index_code"
            ):
                row = _ths_row(db, entry)
                if row:
                    rows[row["code"]] = row
        self._ths_cache = stamp, rows
        return rows

    def _valuation_rows(self) -> list[dict[str, Any]]:
        """Valuation rows in VALUATION_UNIVERSE order (fixed A-share order)."""
        order = {(section, code): index for index, (section, _n, code, _m)
                 in enumerate(VALUATION_UNIVERSE)}
        rows = self._rows("workbench_valuation_row")
        return sorted(rows, key=lambda r: order.get(
            (r["section"], r["code"]), len(order)))

    def save(self, table: str, payload: dict[str, Any]) -> dict[str, Any]:
        if table == "workbench_item":
            return publishing.save_article(self.db, payload, _now())
        if table == "workbench_asset" and not str(payload.get("name", "")).strip():
            raise ValueError("请填写素材名称")
        columns = [name for name, _d, _c in TABLES[table] if name != "id"]
        row = {c: payload.get(c) for c in columns if c in payload}
        for flag in ("deliver_html", "deliver_copy", "deliver_images", "ready"):
            if flag in row:
                row[flag] = 1 if row[flag] else 0
        row["updated_at"] = _now()
        with self.db.connect() as connection:
            if payload.get("id"):
                assignments = ", ".join(f"{c} = ?" for c in row)
                connection.execute(
                    f"UPDATE {table} SET {assignments} WHERE id = ?",
                    [*row.values(), payload["id"]])
                row_id = payload["id"]
            else:
                names = list(row)
                cursor = connection.execute(
                    f"INSERT INTO {table} ({', '.join(names)}) "
                    f"VALUES ({', '.join('?' for _ in names)})",
                    [row[c] for c in names])
                row_id = cursor.lastrowid
        return {"ok": True, "id": row_id}

    def delete(self, table: str, row_id: int) -> dict[str, Any]:
        with self.db.connect() as connection:
            if table == "workbench_item":
                connection.execute("DELETE FROM workbench_cover WHERE id = ?", (row_id,))
                connection.execute("DELETE FROM workbench_tech WHERE id = ?", (row_id,))
                connection.execute("DELETE FROM workbench_delivery WHERE id = ?", (row_id,))
            connection.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
        return {"ok": True}

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.db.connect() as connection:
            for key, value in payload.items():
                connection.execute(
                    "INSERT INTO workbench_setting VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "updated_at = excluded.updated_at",
                    (key, str(value), _now()))
        return {"ok": True}

    # -- valuation recompute from stored index history -------------------
    def refresh_valuation(self) -> dict[str, Any]:
        """Recompute PE/PB 10y percentiles from tables in this database.

        PE prefers index_valuation_daily (CSI official PE, plus Legulegu
        PE for ChiNext and Shenzhen Component), falling back to each
        index daily table's pe_ttm; PB from index_pb_monthly. Rows
        without stored history are left untouched.
        """
        updated, skipped = [], []
        with self.db.connect() as connection:
            rows = [dict(r) for r in connection.execute(
                "SELECT * FROM workbench_valuation_row ORDER BY id")]
            for row in rows:
                changes: dict[str, Any] = {}
                global_row = _global_major_row(
                    connection, row["code"], row["metric"],
                )
                if global_row:
                    changes.update(global_row)
                else:
                    found = None
                    if row["code"] and _table_exists(
                            connection, "index_valuation_daily"):
                        found = _percentile(
                            connection, "index_valuation_daily", "pe_ttm",
                            "trade_date", where="index_code = ?",
                            params=(row["code"],))
                    table = PE_TABLES.get(row["code"])
                    if not found and table and _table_exists(connection, table):
                        found = _percentile(connection, table, "pe_ttm",
                                            "trade_date")
                    if found:
                        value, pct5, pct10, day, start = found
                        changes.update(pe_value=f"{value:.2f}倍",
                                       pe_pct_5y=pct5, pe_pct_10y=pct10,
                                       data_date=day)
                        if row["metric"] == "PE":
                            changes["sample_start"] = start
                    if row["code"] and _table_exists(connection,
                                                      "index_pb_monthly"):
                        found = _percentile(
                            connection, "index_pb_monthly", "pb", "month_end_date",
                            where="index_code = ?", params=(row["code"],))
                        if found:
                            value, pct5, pct10, _day, start = found
                            changes.update(pb_value=f"{value:.2f}倍",
                                           pb_pct_5y=pct5, pb_pct_10y=pct10)
                            if row["metric"] == "PB":
                                changes["sample_start"] = start
                if not changes:
                    skipped.append(row["name"])
                    continue
                combined = {**row, **changes}
                _apply_temperature(combined)
                changes.update({
                    "pct_5y": combined["pct_5y"],
                    "pct_10y": combined["pct_10y"],
                })
                for derived in ("temperature", "temperature_5y", "temperature_10y"):
                    changes.pop(derived, None)
                metric = row["metric"].upper()
                if metric == "PE" and combined.get("pe_value"):
                    changes["current_value"] = combined["pe_value"]
                elif metric == "PB" and combined.get("pb_value"):
                    changes["current_value"] = combined["pb_value"]
                changes["updated_at"] = _now()
                assignments = ", ".join(f"{c} = ?" for c in changes)
                connection.execute(
                    f"UPDATE workbench_valuation_row SET {assignments} "
                    "WHERE id = ?", [*changes.values(), row["id"]])
                updated.append(row["name"])
            settings = _rate_settings(connection)
        if settings:
            self.save_settings(settings)
        self._ths_cache = (None, {})
        ths = self._ths_rows()
        names = {r["name"] for r in ths.values() if r.get("data_date")}
        updated.extend(sorted(names.difference(updated)))
        skipped = [name for name in skipped if name not in names]
        return {"ok": True, "updated": updated, "skipped": skipped,
                "settings": settings}


    # -- console tasks (all daily operations as buttons) -----------------
    def _busy(self) -> bool:
        return bool(self.catchup_state.get("running")
                    or self.daily_state.get("running")
                    or any(t.get("running")
                           for t in self.task_states.values()))

    def _latest_report(self, pattern: str) -> dict[str, Any] | None:
        directory = self._reports_dir()
        if not directory.exists():
            return None
        candidates = sorted(directory.glob(pattern),
                            key=lambda path: path.name)
        if not candidates:
            return None
        path = candidates[-1]
        return {"name": path.name, "path": str(path),
                "generated_at": datetime.fromtimestamp(
                    path.stat().st_mtime, SHANGHAI).strftime("%Y-%m-%d %H:%M")}

    def _task_catalog(self) -> list[dict[str, Any]]:
        catalog = []
        for task_id, label, _argv, pattern in REPORT_TASKS:
            catalog.append({
                "id": task_id, "label": label, "group": "报告生成",
                "state": self.task_states.get(task_id, {"running": False}),
                "latest": self._latest_report(pattern)})
        catalog.append({
            "id": "full-history", "group": "数据抓取",
            "label": "全量补历史数据（指数、估值PE、PB、同花顺简况和基金估值、国证快照、日历）",
            "state": self.task_states.get("full-history",
                                          {"running": False}),
            "latest": None})
        for dataset, label in INGEST_DATASETS:
            for mode, suffix in (("inc", "增量"), ("full", "全量")):
                task_id = f"ingest:{dataset}:{mode}"
                catalog.append({
                    "id": task_id, "group": "数据抓取",
                    "label": f"{label}（{dataset}）{suffix}",
                    "module_label": f"{label}（{dataset}）",
                    "button": suffix,
                    "dataset": dataset, "mode": mode,
                    "category": BY_NAME[dataset].group, "name": label,
                    "state": self.task_states.get(task_id,
                                                  {"running": False}),
                    "latest": None})
        catalog.append({
            "id": "run-tests", "group": "维护", "label": "跑全部测试",
            "state": self.task_states.get("run-tests", {"running": False}),
            "latest": None})
        return catalog

    def _task_argv_steps(self, task_id: str) -> list[list[str]] | None:
        for tid, _label, argv, _pattern in REPORT_TASKS:
            if tid == task_id:
                return [argv]
        if task_id == "full-history":
            return FULL_HISTORY_STEPS
        if task_id.startswith("ingest:"):
            if task_id.count(":") != 2:
                return None
            _, dataset, mode = task_id.split(":")
            if dataset not in BY_NAME:
                return None
            argv = ["ingest", dataset]
            if mode == "full":
                argv.append("--refresh")
            elif mode != "inc":
                return None
            return [argv]
        return None

    def start_task(self, task_id: str) -> dict[str, Any]:
        if task_id != "run-tests" and self._task_argv_steps(task_id) is None:
            return {"ok": False, "error": f"未知任务 {task_id}"}
        with self._lock:
            if self._busy():
                return {"ok": False,
                        "error": "已有任务正在运行，等它完成再点"}
            self.task_states[task_id] = {
                "running": True, "started_at": _now(), "result": None,
                "logs": []}
        thread = threading.Thread(target=self._run_task, args=(task_id,),
                                  daemon=True)
        thread.start()
        return {"ok": True}

    def _append_task_log(self, task_id: str, line: str) -> None:
        text = str(line).rstrip()
        if not text:
            return
        with self._lock:
            state = self.task_states.setdefault(
                task_id, {"running": False, "logs": []})
            logs = state.setdefault("logs", [])
            logs.append(text)
            if len(logs) > 2000:
                del logs[:-2000]

    def _task_logs_text(self, task_id: str) -> str:
        logs = self.task_states.get(task_id, {}).get("logs") or []
        return "\n".join(logs)

    def _run_task(self, task_id: str) -> None:
        handler = _TaskLogHandler(self, task_id)
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
        root = logging.getLogger()
        root.addHandler(handler)
        self._append_task_log(task_id, f"{_now()} 开始 {task_id}")
        try:
            if task_id == "run-tests":
                summary, detail = self._run_tests(task_id)
            else:
                summary, detail = self._run_cli_steps(task_id)
            self._append_task_log(task_id, f"{_now()} 完成 {task_id}")
            logs = list(self.task_states.get(task_id, {}).get("logs") or [])
            self.task_states[task_id] = {
                "running": False, "finished_at": _now(),
                "logs": logs,
                "result": {"ok": True, "summary": summary,
                           "detail": "\n".join(logs) or detail}}
        except Exception as error:  # surfaced in console, never silent
            LOG.exception("workbench task %s failed", task_id)
            logs = list(self.task_states.get(task_id, {}).get("logs") or [])
            self.task_states[task_id] = {
                "running": False, "finished_at": _now(),
                "logs": logs,
                "result": {"ok": False, "error": str(error),
                           "detail": "\n".join(logs) or str(error)}}
        finally:
            root.removeHandler(handler)

    def _run_cli_steps(self, task_id: str) -> tuple[str, str]:
        from .cli import main as cli_main

        outputs = []
        for argv in self._task_argv_steps(task_id) or []:
            command = " ".join(argv)
            self._append_task_log(task_id, f"运行 market-close {command}")
            stdout = _LogStream(
                lambda line, current=task_id: self._append_task_log(
                    current, line))
            stderr = _LogStream(
                lambda line, current=task_id: self._append_task_log(
                    current, line))
            try:
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = cli_main(["--state-dir", str(self.state_dir),
                                     *argv])
            except SystemExit as error:
                stdout.flush()
                stderr.flush()
                raise RuntimeError(_cli_error_message(
                    error, stderr.getvalue())) from error
            stdout.flush()
            stderr.flush()
            if code:
                raise RuntimeError(_cli_error_message(
                    RuntimeError(f"退出码 {code}"), stderr.getvalue()))
            outputs.append(stdout.getvalue().strip())
            if stderr.getvalue().strip():
                outputs.append(stderr.getvalue().strip())
        if task_id.startswith(("ingest:ths-market:", "ingest:ths-valuation:")):
            self._ths_cache = (None, {})
            note = f"同花顺估值已重算，共 {len(self._ths_rows())} 个指数"
            outputs.append(note)
            self._append_task_log(task_id, note)
        if task_id == "full-history" or task_id.startswith(
                ("ingest:index-valuation", "ingest:index-pb")):
            valuation = self.refresh_valuation()
            note = "估值分位已重算：" + "、".join(valuation["updated"])
            outputs.append(note)
            self._append_task_log(task_id, note)
        detail = "\n".join(text for text in outputs if text)
        lines = [line for line in detail.splitlines() if line.strip()]
        summary = lines[-1] if lines else "完成"
        return summary, detail[-8000:]

    def _run_tests(self, task_id: str = "run-tests") -> tuple[str, str]:
        # Tests run in a subprocess so a crashing test cannot take the
        # workbench down; sys.executable is the project venv python.
        root = Path.cwd()
        if not (root / "tests").is_dir():
            root = self.state_dir.resolve().parent
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, [str(root / "src"), env.get("PYTHONPATH", "")]))
        self._append_task_log(task_id, "运行全部测试")
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
            cwd=root, env=env, capture_output=True, text=True,
            timeout=1800)
        detail = (proc.stdout + proc.stderr)[-8000:]
        for line in detail.splitlines():
            self._append_task_log(task_id, line)
        match = re.search(r"Ran (\d+) tests", detail)
        count = match.group(1) if match else "?"
        if proc.returncode:
            raise RuntimeError(f"测试失败（共 {count} 个）：\n{detail}")
        return f"{count} 个测试全部通过", detail

    def report_html(self, task_id: str) -> tuple[bytes, str] | None:
        for tid, _label, _argv, pattern in REPORT_TASKS:
            if tid == task_id:
                latest = self._latest_report(pattern)
                if latest is None:
                    return None
                path = Path(latest["path"])
                content_type = {".html": "text/html; charset=utf-8",
                                ".png": "image/png"}.get(
                                    path.suffix,
                                    "text/plain; charset=utf-8")
                try:
                    return path.read_bytes(), content_type
                except OSError:
                    return None
        return None

    def valuation_article_html(self) -> str:
        state = self.state()
        return render_valuation_article(
            state["valuation_rows"],
            state["settings"],
        )

    def restart(self) -> dict[str, Any]:
        """Re-exec this process so updated code takes effect by button."""
        with self._lock:
            if self._busy():
                return {"ok": False,
                        "error": "有任务正在运行，完成后再重启"}
        argv = [sys.executable, "-m", "market_close_agent.cli",
                "--state-dir", str(self.state_dir), "workbench",
                "--host", self.host, "--port", str(self.port)]

        def _exec() -> None:
            # Listening socket is close-on-exec; SO_REUSEADDR lets the
            # new process bind the same port right away.
            os.execv(sys.executable, argv)

        threading.Timer(0.6, _exec).start()
        return {"ok": True, "summary": "工作台重启中，几秒后刷新页面"}

    # -- catch-up ingest trigger -----------------------------------------
    def start_catchup(self) -> dict[str, Any]:
        with self._lock:
            if self._busy():
                return {"ok": False, "error": "已有任务正在运行，等它完成再点"}
            self.catchup_state = {"running": True, "result": None,
                                  "started_at": _now()}
        thread = threading.Thread(target=self._run_catchup, daemon=True)
        thread.start()
        return {"ok": True}

    def _run_catchup(self) -> None:
        try:
            from .ingest.catchup import catch_up_recent
            from .ingest.registry import run_ingest
            from .models import DataUnavailable
            from .providers import Requests
            from .store import Store

            now = datetime.now(SHANGHAI)
            transport = Requests(Store(self.state_dir / "market.sqlite3"), 1.0)
            try:
                result = catch_up_recent(self.state_dir, transport,
                                         check_end(now), now)
                if any(
                    row.get("data_date") for row in self._ths_rows().values()
                ):
                    try:
                        stats = run_ingest(self.state_dir, transport, "ths-market",
                                           now.date(), now=now)
                        group = "updated" if stats["upserted"] else "skipped"
                        result[group].append("ths-market")
                    except (DataUnavailable, OSError, sqlite3.Error, ValueError) as error:
                        LOG.warning("同花顺基金估值补库失败 %s", error)
                        result["failed"].append("ths-market")
                        result["errors"]["ths-market"] = str(error)
            finally:
                transport.close()
            valuation = self.refresh_valuation()
            self.catchup_state = {
                "running": False, "finished_at": _now(),
                "result": {**result, "valuation_updated":
                           valuation["updated"]},
            }
        except Exception as error:  # surfaced in the console, never silent
            LOG.exception("workbench catch-up failed")
            self.catchup_state = {"running": False, "finished_at": _now(),
                                  "result": {"error": str(error)}}


    # -- closing daily report trigger ------------------------------------
    def _reports_dir(self) -> Path:
        return self.state_dir / "reports"

    def _latest_daily_report(self) -> dict[str, Any] | None:
        directory = self._reports_dir()
        candidates = []
        for path in directory.glob("daily-*.html") if directory.exists() else ():
            match = re.fullmatch(r"daily-(\d{4}-\d{2}-\d{2})", path.stem)
            if match:
                candidates.append((match[1], path))
        if not candidates:
            return None
        day, path = max(candidates)
        generated_at = datetime.fromtimestamp(
            path.stat().st_mtime, SHANGHAI).strftime("%Y-%m-%d %H:%M")
        return {"trade_date": day, "html": str(path),
                "generated_at": generated_at}

    def _sync_daily_pipeline_item(self, latest: dict[str, Any]) -> None:
        """Upsert today's daily report into the publishing pipeline.

        One item per trade date. The item title is the article headline
        (first line of the daily markdown, date in parentheses);
        regenerating the same day updates delivery flags but never
        moves an item the user already marked 已发布 back to 待发布.
        """
        title = f"收盘日报 {latest['trade_date']}"
        md_path = Path(latest["html"]).with_suffix(".md")
        try:
            first = md_path.read_text(encoding="utf-8").splitlines()[0]
            if first.startswith("# "):
                title = first[2:].strip()
        except (OSError, IndexError):
            pass
        note = f"收盘日报 · 数据日期 {latest['trade_date']}"
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT id, status FROM workbench_item"
                " WHERE report_date = ?",
                (latest["trade_date"],)).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO workbench_item (title, col, status, priority,"
                    " plan_date, note, deliver_html, deliver_copy,"
                    " deliver_images, updated_at, report_date)"
                    " VALUES (?, '收盘日报', '待发布', '高', ?, ?, 1, 1, 1, ?, ?)",
                    (title, latest["trade_date"], note, _now(), latest["trade_date"]))
            else:
                status = row[1] if row[1] == "已发布" else "待发布"
                connection.execute(
                    "UPDATE workbench_item SET title = ?,"
                    " status = ?,"
                    " revision = revision + 1, deliver_html = 1,"
                    " deliver_copy = 1, deliver_images = 1, updated_at = ?"
                    " WHERE id = ?",
                    (title, status, _now(), row[0]))

    def latest_daily_html(self, trade_date: str | None = None) -> bytes | None:
        latest = self._latest_daily_report()
        if latest is None or (trade_date is not None and latest["trade_date"] != trade_date):
            return None
        try:
            return Path(latest["html"]).read_bytes()
        except OSError:
            return None

    def _daily_target_date(self, now: datetime | None = None) -> date:
        """Trade date the daily button should generate for.

        Trading day at/after 16:00 Shanghai: today. Otherwise (weekend,
        holiday, or before the close) the most recent A-share trading
        day, so the report never passes intraday data off as the close
        and the button also works on Sunday. Judged from the stored
        market_calendar, falling back to the SSE Composite daily table,
        then to the previous weekday.
        """
        now = now or datetime.now(SHANGHAI)
        today = now.date()
        calendar_open: bool | None = None
        latest_before: date | None = None
        try:
            with self.db.connect() as connection:
                if _table_exists(connection, "market_calendar"):
                    row = connection.execute(
                        "SELECT cn_open FROM market_calendar"
                        " WHERE trade_date = ?",
                        (today.isoformat(),)).fetchone()
                    if row is not None:
                        calendar_open = bool(row[0])
                    row = connection.execute(
                        "SELECT MAX(trade_date) FROM market_calendar"
                        " WHERE cn_open = 1 AND trade_date < ?",
                        (today.isoformat(),)).fetchone()
                    if row and row[0]:
                        latest_before = date.fromisoformat(row[0])
                if latest_before is None and _table_exists(
                        connection, "index_szzs"):
                    row = connection.execute(
                        "SELECT MAX(trade_date) FROM index_szzs"
                        " WHERE trade_date < ?",
                        (today.isoformat(),)).fetchone()
                    if row and row[0]:
                        latest_before = date.fromisoformat(row[0])
        except sqlite3.Error:
            LOG.exception("daily target date lookup failed")
        is_trading_day = (calendar_open if calendar_open is not None
                          else today.weekday() < 5)
        if is_trading_day and (now.hour, now.minute) >= (16, 0):
            return today
        if latest_before is not None:
            return latest_before
        day = today - timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        return day

    def start_daily(self) -> dict[str, Any]:
        target = self._daily_target_date()
        with self._lock:
            if self._busy():
                return {"ok": False, "error": "已有任务正在运行，等它完成再点"}
            self.daily_state = {"running": True, "result": None,
                                "started_at": _now(),
                                "target_date": target.isoformat(),
                                "latest": self._latest_daily_report()}
        thread = threading.Thread(target=self._run_daily, args=(target,),
                                  daemon=True)
        thread.start()
        return {"ok": True, "target_date": target.isoformat()}

    def _run_daily(self, target: date | None = None) -> None:
        target = target or self._daily_target_date()
        err_buffer = io.StringIO()
        try:
            # Lazy import: cli imports this module for the workbench task.
            # Calling cli.main directly reuses the exact daily flow
            # (catch-up ingest, snapshot, modules, prune) in-process.
            # --date pins the most recent closed trading day on
            # weekends/before 16:00 instead of failing on "today".
            from .cli import main as cli_main

            with redirect_stderr(err_buffer):
                code = cli_main(
                    ["--state-dir", str(self.state_dir), "daily",
                     "--date", target.isoformat()])
            if code:
                raise RuntimeError(_cli_error_message(
                    RuntimeError(f"日报生成退出码 {code}"),
                    err_buffer.getvalue()))
            latest = self._latest_daily_report()
            if latest is None:
                raise RuntimeError("日报生成后未找到 daily-*.html")
            self._sync_daily_pipeline_item(latest)
            self.daily_state = {
                "running": False, "finished_at": _now(), "latest": latest,
                "target_date": target.isoformat(),
                "result": {"trade_date": latest["trade_date"],
                           "target_date": target.isoformat(),
                           "html": latest["html"]},
            }
        except SystemExit as error:  # cli.exit on DataUnavailable etc.
            LOG.exception("workbench daily report failed")
            message = _cli_error_message(error, err_buffer.getvalue())
            self.daily_state = {
                "running": False, "finished_at": _now(),
                "latest": self._latest_daily_report(),
                "target_date": target.isoformat(),
                "result": {"error": message, "detail": message},
            }
        except Exception as error:  # surfaced in the console, never silent
            LOG.exception("workbench daily report failed")
            message = _cli_error_message(error, err_buffer.getvalue())
            self.daily_state = {
                "running": False, "finished_at": _now(),
                "latest": self._latest_daily_report(),
                "target_date": target.isoformat(),
                "result": {"error": message, "detail": message},
            }


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,)).fetchone() is not None


def _apply_temperature(row: dict[str, Any]) -> dict[str, Any]:
    """Average available PE/PB percentiles: equal weights, sole metric gets 1."""
    for horizon in ("5y", "10y"):
        available = [
            float(row[f"{key}_pct_{horizon}"])
            for key in ("pe", "pb")
            if isinstance(row.get(f"{key}_pct_{horizon}"), (int, float))
        ]
        temperature = (
            round(sum(available) / len(available), 1) if available else None
        )
        row[f"temperature_{horizon}"] = temperature
        row[f"pct_{horizon}"] = temperature
    row["temperature"] = (
        row["temperature_10y"]
        if row["temperature_10y"] is not None
        else row["temperature_5y"]
    )
    return row


def _ths_row(db: sqlite3.Connection, entry: sqlite3.Row) -> dict | None:
    market_name = entry["market_table"] or ""
    f10_name = entry["table_name"] or ""
    if market_name:
        fund_code = entry["fund_code"] or ""
        try:
            expected = market_table(fund_code)
        except DataUnavailable:
            return None
        if expected != market_name:
            return None
        table = market_name
        columns = (("pe", "pe"), ("pb", "pb"))
        source = "同花顺基金"
        identity = fund_code
    elif f10_name:
        table = f10_name
        columns = (("pe", "pe_ttm"), ("pb", "pb_mrq"))
        source = "同花顺F10"
        identity = entry["index_code"]
    else:
        return None
    code = entry["index_code"]
    section = {"宽基": "其他宽基", "行业": "行业指数", "主题": "主题指数"}.get(
        entry["category"], entry["category"])
    section = section or "其他宽基"
    name = entry["index_name"]
    metric = entry["main_metric"] or "PE"
    for group, label, existing, universe_metric in VALUATION_UNIVERSE:
        if existing == code:
            section, name = group, label
            metric = entry["main_metric"] or universe_metric
            break
    row = {"code": code, "name": name, "section": section, "metric": metric,
           "source": source, "full_name": name}
    if identity:
        row["fund_code" if source == "同花顺基金" else "code"] = identity
    if source == "同花顺基金" and entry["market_metadata"]:
        try:
            row["full_name"] = json.loads(
                entry["market_metadata"]
            ).get("name") or name
        except (TypeError, ValueError):
            pass
    if _table_exists(db, table):
        for key, column in columns:
            found = _percentile(
                db, table, column, "trade_date", positive_only=True,
            )
            if not found:
                continue
            value, p5, p10, day, start = found
            row.update({key + "_value": f"{value:.2f}倍", key + "_pct_5y": p5,
                        key + "_pct_10y": p10, key + "_date": day})
            if metric.lower() == key:
                row.update(current_value=row[key + "_value"], sample_start=start)
    dates = [
        row[f"{key}_date"] for key, _column in columns
        if f"{key}_date" in row
    ]
    if dates:
        row["data_date"] = max(dates)
    _apply_temperature(row)
    return row


def _global_major_row(
    db: sqlite3.Connection, code: str, metric: str,
) -> dict[str, Any] | None:
    """Build a valuation-board row from the preferred global-index source."""
    if not code or not _table_exists(db, GLOBAL_VALUATION_CATALOG):
        return None
    entry = db.execute(
        f"SELECT preferred_source, table_name FROM {GLOBAL_VALUATION_CATALOG} "
        "WHERE index_code = ?", (code,),
    ).fetchone()
    if not entry or not entry["preferred_source"] or not entry["table_name"]:
        return None
    table = entry["table_name"]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table) or not _table_exists(
        db, table,
    ):
        return None
    row: dict[str, Any] = {}
    dates: list[str] = []
    for key, column in (("pe", "pe_ttm"), ("pb", "pb_mrq")):
        found = _percentile(
            db, table, column, "trade_date", positive_only=True,
        )
        if not found:
            continue
        value, pct5, pct10, day, start = found
        row.update({
            key + "_value": f"{value:.2f}倍",
            key + "_pct_5y": pct5,
            key + "_pct_10y": pct10,
        })
        dates.append(day)
        if metric.lower() == key:
            row["sample_start"] = start
    if not dates:
        return None
    row["data_date"] = max(dates)
    return _apply_temperature(row)


def _percentile(connection: sqlite3.Connection, table: str, column: str,
                date_column: str, where: str = "",
                params: tuple = (), positive_only: bool = False) -> tuple | None:
    """Latest value with trailing 5y/10y percentiles and sample start."""
    clause = f"WHERE {column} IS NOT NULL" + (f" AND {where}" if where else "")
    rows = connection.execute(
        f"SELECT {date_column} AS day, {column} AS value FROM {table} "
        f"{clause} ORDER BY {date_column}", params).fetchall()
    if not rows or (not positive_only and len(rows) < 20):
        return None
    latest_day = date.fromisoformat(rows[-1]["day"])
    latest = rows[-1]["value"]

    def pct(days: int) -> float | None:
        if positive_only and latest <= 0:
            return None
        start = (latest_day - timedelta(days=days)).isoformat()
        values = [row["value"] for row in rows if row["day"] >= start
                  and (not positive_only or row["value"] > 0)]
        if positive_only and len(values) < 20:
            return None
        return round(100.0 * sum(1 for v in values if v <= latest)
                     / len(values), 1)

    return latest, pct(1826), pct(3653), rows[-1]["day"], rows[0]["day"]


def _rate_settings(connection: sqlite3.Connection) -> dict[str, str]:
    settings: dict[str, str] = {}
    rates: dict[str, tuple[str, float]] = {}
    for key, table in (("cn10y", "cn_treasury_10y"),
                       ("us10y", "us_treasury_10y")):
        if not _table_exists(connection, table):
            continue
        row = connection.execute(
            f"SELECT trade_date, yield_pct FROM {table} "
            "WHERE yield_pct IS NOT NULL ORDER BY trade_date DESC LIMIT 1"
        ).fetchone()
        if row:
            rates[key] = (row["trade_date"], row["yield_pct"])
            settings[key] = f"{row['yield_pct']:.2f}%"
    if len(rates) == 2:
        settings["spread"] = f"{rates['cn10y'][1] - rates['us10y'][1]:.2f}个百分点"
        settings["data_date"] = max(day for day, _v in rates.values())
    return settings


def serve(state_dir: Path, host: str = "127.0.0.1", port: int = 8765) -> None:
    # Application logs go to .state/logs/workbench.log via stdlib
    # RotatingFileHandler (256 MB per file, 5 files total).
    setup_workbench_logging(state_dir)
    workbench = Workbench(state_dir)
    workbench.host = host
    workbench.port = port

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, payload: Any, status: int = 200,
                  content_type: str = "application/json; charset=utf-8",
                  no_cache: bool = False) -> None:
            body = payload if isinstance(payload, bytes) else (
                payload.encode() if isinstance(payload, str)
                else json.dumps(payload, ensure_ascii=False).encode())
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if no_cache:
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                self._send(PAGE, content_type="text/html; charset=utf-8",
                           no_cache=True)
            elif self.path in ("/assets/city.jpg", "/assets/flight.jpg", "/assets/oil.jpg"):
                asset = Path(__file__).parent / "assets" / Path(self.path).name
                self._send(asset.read_bytes(), content_type="image/jpeg")
            elif match := re.fullmatch(r"/cover/(\d+)(?:\?v=\d+)?", self.path):
                with workbench.db.connect() as conn:
                    cover = conn.execute(
                        "SELECT image, mime FROM workbench_cover WHERE id = ?", (match[1],)
                    ).fetchone()
                if cover:
                    self._send(cover["image"], content_type=cover["mime"], no_cache=True)
                else:
                    self._send({"error": "未设置封面"}, 404)
            elif self.path == "/assets/wechat-qrcode.png":
                asset = Path(__file__).parent / "assets" / "wechat_qrcode.png"
                if asset.exists():
                    self._send(asset.read_bytes(), content_type="image/png")
                else:
                    self._send({"error": "not found"}, 404)
            elif self.path == "/daily-report" or self.path.startswith("/daily-report?date="):
                expected = self.path.partition("?date=")[2] if "?" in self.path else None
                html = workbench.latest_daily_html(expected)
                if html is None:
                    self._send({"error": "未找到对应的日报文件"}, 404)
                else:
                    self._send(html, content_type="text/html; charset=utf-8",
                               no_cache=True)
            elif self.path == "/valuation-article":
                self._send(workbench.valuation_article_html(),
                           content_type="text/html; charset=utf-8",
                           no_cache=True)
            elif self.path.startswith("/report/"):
                found = workbench.report_html(self.path.removeprefix(
                    "/report/"))
                if found is None:
                    self._send({"error": "尚无该报告，请先生成"}, 404)
                else:
                    body, content_type = found
                    self._send(body, content_type=content_type,
                               no_cache=True)
            elif self.path == "/api/tech":
                self._send(workbench.radar(), no_cache=True)
            elif match := re.fullmatch(r"/api/illustrations/(\d+)", self.path):
                with workbench.db.connect() as conn:
                    figures = tech_article.images(conn, match[1])
                self._send(tech_article.data_urls(figures), no_cache=True)
            elif (match := re.fullmatch(r"/api/research/([a-z]+)", self.path)) and match[1] in data_center.GROUPS:
                try:
                    with workbench.db.connect() as conn:
                        conn.execute("BEGIN")
                        result = data_center.research_data(conn, match[1], workbench.state_dir / THS_DATABASE)
                except sqlite3.Error:
                    LOG.exception("Cannot read research series")
                    self._send({"error": "读取历史数据失败，请查看工作台日志"}, 500)
                else:
                    self._send(result, no_cache=True)
            elif self.path == "/api/warehouse":
                self._send(check_recent(workbench.state_dir, check_end(datetime.now(SHANGHAI))),
                           no_cache=True)
            elif self.path == "/api/state":
                self._send(workbench.state(), no_cache=True)
            else:
                self._send({"error": "not found"}, 404)

        def do_POST(self) -> None:
            if self.path.startswith("/api/wechat/"):
                allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
                hostname = self.headers.get("Host", "")
                if (self.client_address[0] != "127.0.0.1" or hostname not in allowed
                        or self.headers.get("Origin") != f"http://{hostname}"
                        or self.headers.get_content_type() != "application/json"):
                    self._send({"ok": False, "error": "请从本机工作台操作"}, 403)
                    return
            length = int(self.headers.get("Content-Length") or 0)
            if length < 0 or length > 10 * 1024 * 1024:
                self._send({"ok": False, "error": "请求体过大"}, 413)
                return
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                payload = {}
            routes = {
                "/api/tech": lambda: workbench.radar(refresh=True),
                "/api/wechat/sync": lambda: wechat.sync_dot(workbench.db, state_dir),
                "/api/wechat/connect": lambda: wechat.connect(
                    state_dir, payload.get("secret", "")),
                "/api/wechat/draft": lambda: wechat.deliver(
                    workbench.db, state_dir, int(payload["id"]), _now(), int(payload["revision"])),
                "/api/items": lambda: workbench.save("workbench_item", payload),
                "/api/sources": lambda: publishing.import_sources(
                    workbench.db, payload.get("entries"), _now()),
                "/api/assets": lambda: workbench.save("workbench_asset", payload),
                "/api/indicators": lambda: workbench.save(
                    "workbench_indicator", payload),
                "/api/refresh-valuation": workbench.refresh_valuation,
                "/api/catchup": workbench.start_catchup,
                "/api/daily": workbench.start_daily,
                "/api/task": lambda: workbench.start_task(
                    str(payload.get("id", ""))),
                "/api/restart": workbench.restart,
            }
            delete_tables = {
                "/api/items/delete": "workbench_item",
                "/api/assets/delete": "workbench_asset",
                "/api/indicators/delete": "workbench_indicator",
            }
            try:
                if self.path in routes:
                    self._send(routes[self.path]())
                elif self.path in delete_tables:
                    self._send(workbench.delete(delete_tables[self.path],
                                                int(payload["id"])))
                else:
                    self._send({"error": "not found"}, 404)
            except ValueError as error:
                self._send({"ok": False, "error": str(error)}, 400)
            except Exception as error:
                LOG.exception("workbench request failed")
                self._send({"ok": False, "error": str(error)}, 500)

    server = ThreadingHTTPServer((host, port), Handler)
    LOG.info("投研工作台: http://%s:%s  (Ctrl+C 停止)", host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
