import csv
import io
import re
from datetime import date
from typing import NamedTuple

from .models import DataUnavailable, compact

VARIETIES = ("IF", "IC", "IM", "IH")
CITIC_MEMBER = "中信期货"
CITIC_CLIENT = "中信期货(代客)"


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
            raise ValueError("position rank CSV header is missing")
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
            f"CFFEX {variety} ranks unavailable for {day}: {error}"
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
            if member == CITIC_CLIENT:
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
