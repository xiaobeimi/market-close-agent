import csv
import io
import re
from datetime import date
from itertools import pairwise
from typing import Any, NamedTuple

from .models import DataUnavailable, compact

FUTURES_INDEX_CODES = {
    "IF": "000300",
    "IC": "000905",
    "IM": "000852",
    "IH": "000016",
}
VARIETIES = tuple(FUTURES_INDEX_CODES)
CITIC_MEMBER = "中信期货"
CITIC_CLIENT = "中信期货(代客)"
CITIC_CLIENT_NAMES = {CITIC_MEMBER, "中信期货(经纪)", CITIC_CLIENT}


def is_citic_futures(member: str) -> bool:
    return member in CITIC_CLIENT_NAMES


class RankPosition(NamedTuple):
    long_member: str
    long_hands: int
    long_change: int
    short_member: str
    short_hands: int
    short_change: int


def parse_position_rank(content: bytes, day: date, variety: str) -> list[RankPosition]:
    contracts: dict[str, dict[int, RankPosition]] = {}
    try:
        reader = csv.reader(io.StringIO(content.decode("gbk")))
        header = next(reader, [])
        if header[:3] != ["交易日", "合约", "排名"]:
            raise ValueError("中金所持仓排名文件尚未公布或格式无效")
        next(reader, None)
        for raw in reader:
            if not raw:
                continue
            columns = [value.strip() for value in raw]
            raw_day, symbol, rank = columns[:3]
            if rank in ("", "合计"):
                continue
            rank_number = int(rank)
            if not 1 <= rank_number <= 20:
                continue
            if raw_day != compact(day) or not re.fullmatch(
                rf"{variety}\d{{2}}(?:0[1-9]|1[0-2])", symbol
            ):
                raise ValueError("unexpected position rank date or contract")
            if symbol[2:] < day.strftime("%y%m"):
                continue
            positions = contracts.setdefault(symbol, {})
            if rank_number in positions:
                raise ValueError(f"duplicate rank for {symbol}")
            positions[rank_number] = RankPosition(
                columns[6].replace("（", "(").replace("）", ")"),
                int(columns[7] or 0),
                int(columns[8] or 0),
                columns[9].replace("（", "(").replace("）", ")"),
                int(columns[10] or 0),
                int(columns[11] or 0),
            )
        active = []
        for symbol, positions in contracts.items():
            if set(positions) != set(range(1, len(positions) + 1)):
                raise ValueError(f"incomplete ranks for {symbol}")
            if any(row.long_hands or row.short_hands for row in positions.values()):
                active.extend(positions.values())
        if active:
            return active
        raise ValueError("no active contracts with published positions")
    except (ValueError, IndexError, csv.Error) as error:
        raise DataUnavailable(
            f"中金所 {variety} {day} 持仓排名不可用：{error}"
        ) from error


def parse_rank_table(frame: Any, day: date, variety: str) -> list[RankPosition]:
    contracts: dict[str, dict[int, RankPosition]] = {}
    try:
        rows = frame.to_dict("records") if hasattr(frame, "to_dict") else list(frame)
        for row in rows:
            if str(row.get("variety", "")).upper() != variety:
                continue
            symbol = str(row["symbol"]).strip()
            rank_number = int(row["rank"])
            if not 1 <= rank_number <= 20:
                continue
            if not re.fullmatch(rf"{variety}\d{{2}}(?:0[1-9]|1[0-2])", symbol):
                raise ValueError("unexpected position rank date or contract")
            if symbol[2:] < day.strftime("%y%m"):
                continue
            positions = contracts.setdefault(symbol, {})
            if rank_number in positions:
                raise ValueError(f"duplicate rank for {symbol}")
            positions[rank_number] = RankPosition(
                str(row["long_party_name"]).replace("（", "(").replace("）", ")"),
                int(row["long_open_interest"] or 0),
                int(row["long_open_interest_chg"] or 0),
                str(row["short_party_name"]).replace("（", "(").replace("）", ")"),
                int(row["short_open_interest"] or 0),
                int(row["short_open_interest_chg"] or 0),
            )
        active = []
        for symbol, positions in contracts.items():
            if set(positions) != set(range(1, len(positions) + 1)):
                raise ValueError(f"incomplete ranks for {symbol}")
            if any(row.long_hands or row.short_hands for row in positions.values()):
                active.extend(positions.values())
        if active:
            return active
        raise ValueError("中金所持仓排名文件尚未公布或格式无效")
    except (ValueError, TypeError, KeyError) as error:
        raise DataUnavailable(
            f"中金所 {variety} {day} 持仓排名不可用：{error}"
        ) from error


def aggregate_positions(ranks: list[RankPosition]) -> list[dict[str, str | int]]:
    groups = [
        {
            "scope": "中信期货代客合计",
            "long": 0,
            "short": 0,
            "long_change": 0,
            "short_change": 0,
        },
        {
            "scope": "其他机构合计",
            "long": 0,
            "short": 0,
            "long_change": 0,
            "short_change": 0,
        },
    ]
    for row in ranks:
        for side, member, hands, change in (
            ("long", row.long_member, row.long_hands, row.long_change),
            ("short", row.short_member, row.short_hands, row.short_change),
        ):
            if is_citic_futures(member):
                group = groups[0]
            elif member and not member.startswith(CITIC_MEMBER):
                group = groups[1]
            else:
                continue
            group[side] += hands
            group[f"{side}_change"] += change
    for group in groups:
        group["net"] = group["long"] - group["short"]
        group["net_change"] = group["long_change"] - group["short_change"]
    return groups


def position_change_frequencies(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    returns = {
        (row["trade_date"], row["variety"]): row["index_change_pct"] for row in history
    }
    next_sessions = dict(pairwise(sorted({day for day, _ in returns})))
    totals = {}
    for row in history:
        changes = tuple(
            (group["scope"], (group["net_change"] > 0) - (group["net_change"] < 0))
            for group in row["positions"] or []
        )
        conditions = [(), *((group,) for group in changes)]
        if len(changes) == 2:
            conditions.append(changes)
        following = next_sessions.get(row["trade_date"])
        change = returns.get((following, row["variety"])) if following else None
        outcome = None
        if change is not None:
            outcome = "up" if change > 0 else "down" if change < 0 else "flat"
        for condition in conditions:
            counts = totals.setdefault(condition, dict.fromkeys(("up", "down", "flat"), 0))
            if outcome is not None:
                counts[outcome] += 1
    return [
        {
            "conditions": [
                {"scope": scope, "direction": sign} for scope, sign in condition
            ],
            "next_session": totals[condition],
        }
        for condition in sorted(
            totals,
            key=lambda groups: (len(groups), tuple((scope, -sign) for scope, sign in groups)),
        )
    ]
