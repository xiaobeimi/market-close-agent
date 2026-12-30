"""Fill recent warehouse gaps before a dated report is generated."""

import logging
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests
from .health import CHECKED, LOOKBACK_DAYS, inspect_dataset
from .registry import DATABASE_NAME, run_ingest

LOG = logging.getLogger(__name__)
REPORT_TASKS = frozenset({
    "daily", "morning", "huijin", "buffett", "market-analysis",
    "industry-momentum", "futures", "leverage",
})


def report_cutoff(task: str, args: Any, today: date) -> date:
    if task in ("daily", "futures", "leverage"):
        return args.date or today
    if task in ("market-analysis", "industry-momentum"):
        return args.end or today
    return today


def catch_up_recent(
    state_dir: Path,
    transport: Requests,
    end: date,
    now: datetime | None = None,
) -> dict[str, Any]:
    window_start = end - timedelta(days=LOOKBACK_DAYS)
    result = {"end": end.isoformat(), "window_start": window_start.isoformat(),
              "updated": [], "skipped": [], "failed": [], "pending": [], "errors": {}}
    if not (state_dir / DATABASE_NAME).is_file():
        LOG.info("本地交易所库不存在，跳过报告前补库")
        return result

    LOG.info("报告生成前检查 %s 至 %s 的缺失数据", window_start, end)
    for item in CHECKED:
        name = item.name
        # Re-read after each dependency. A new index close can change the
        # calendar and the expected dates of the remaining datasets.
        check = inspect_dataset(state_dir, item, end)
        if check["status"] == "error":
            result["failed"].append(name)
            result["errors"][name] = check["message"]
            LOG.warning("%s 检查失败：%s", name, check["message"])
            continue
        if not check["auto"]:
            if check["status"] != "current":
                LOG.info("%s 需要手动初始化或补历史数据", name)
            result["skipped"].append(name)
            continue
        try:
            LOG.info("正在补库 %s", name)
            kwargs = {"since": window_start} if item.supports_since else {}
            run_ingest(state_dir, transport, name, end, False, now, **kwargs)
            after = inspect_dataset(state_dir, item, end)
            if after["status"] == "error":
                raise DataUnavailable(after["message"])
            # Keep the original list of successful calls for API clients.
            result["updated"].append(name)
            if after["status"] != "current":
                result["pending"].append(name)
                LOG.info("%s 已执行，仍有日期未覆盖", name)
        except (DataUnavailable, OSError, sqlite3.Error, ValueError) as error:
            LOG.warning("%s 补库失败：%s", name, error)
            result["failed"].append(name)
            result["errors"][name] = str(error)
    return result
