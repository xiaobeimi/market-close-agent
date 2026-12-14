from itertools import pairwise
from typing import TypedDict

BENCHMARKS = {
    "000016": "上证50",
    "000300": "沪深300",
    "399006": "创业板指",
    "000688": "科创50",
    "399001": "深证成指",
    "000905": "中证500",
    "000852": "中证1000",
    "932000": "中证2000",
}
TENCENT_INDEX_SYMBOLS = {
    "000016": "sh000016",
    "000300": "sh000300",
    "399006": "sz399006",
    "000688": "sh000688",
    "399001": "sz399001",
    "000905": "sh000905",
    "000852": "sh000852",
}
EASTMONEY_INDEX_SECIDS = {"932000": "2.932000"}
TRACKED_ETFS = {
    "510050": "000016",
    "510300": "000300",
    "510310": "000300",
    "510330": "000300",
    "159919": "000300",
    "159915": "399006",
    "588000": "000688",
    "159903": "399001",
    "510500": "000905",
    "512100": "000852",
    "563300": "932000",
}
ETF_CODES = {
    "sse": {code for code in TRACKED_ETFS if not code.startswith("15")},
    "szse": {code for code in TRACKED_ETFS if code.startswith("15")},
}
RETURN_WINDOWS = (5, 20)
SHARE_WINDOWS = (1, *RETURN_WINDOWS)
DAILY_RETURN_WINDOW = 5
LOW_WINDOW = 60
RECENT_WINDOW = 20
NEAR_LOW_PCT = 3.0


class IndexReturn(TypedDict):
    name: str
    percent: float | None


class ShareObservation(TypedDict):
    added: int
    total: int


def recent_daily_returns(
    sessions: list[str], closes: dict[str, dict[str, float]]
) -> dict[str, dict[str, float | None]]:
    returns = {}
    for i in range(max(0, len(sessions) - DAILY_RETURN_WINDOW), len(sessions)):
        day = sessions[i]
        previous = sessions[i - 1] if i else None
        by_code = {}
        for code, prices in closes.items():
            start = prices.get(previous) if previous is not None else None
            end = prices.get(day)
            by_code[code] = (
                (end / start - 1) * 100 if start and end is not None else None
            )
        returns[day] = by_code
    return returns


def rank_index_returns(
    sessions: list[str], closes: dict[str, dict[str, float]]
) -> dict[str, list[IndexReturn]]:
    rankings = {}
    for window in RETURN_WINDOWS:
        rows: list[IndexReturn] = []
        for code, name in BENCHMARKS.items():
            history = closes.get(code, {})
            percent = None
            if len(sessions) > window:
                end = history.get(sessions[-1])
                start = history.get(sessions[-window - 1])
                if end is not None and start is not None:
                    percent = (end / start - 1) * 100
            rows.append(IndexReturn(name=name, percent=percent))
        rows.sort(
            key=lambda row: (
                row["percent"] is not None,
                row["percent"] if row["percent"] is not None else 0.0,
            ),
            reverse=True,
        )
        rankings[str(window)] = rows
    return rankings


def distances_from_low(
    sessions: list[str], closes: dict[str, float]
) -> dict[str, float]:
    distances = {}
    for end in range(
        max(LOW_WINDOW, len(sessions) - RECENT_WINDOW + 1), len(sessions) + 1
    ):
        window = sessions[end - LOW_WINDOW : end]
        if all(day in closes for day in window):
            current = closes[window[-1]]
            low = min(closes[day] for day in window)
            distances[window[-1]] = (current - low) / low * 100
    return distances


def share_statistics(
    sessions: list[str], shares: dict[str, int], low_distances: dict[str, float]
) -> dict:
    today = sessions[-1]
    current = shares.get(today)
    changes = {}
    for window in SHARE_WINDOWS:
        earlier = shares.get(sessions[-window - 1]) if len(sessions) > window else None
        changes[str(window)] = (
            current - earlier if current is not None and earlier is not None else None
        )
    near_low = ShareObservation(added=0, total=0)
    elsewhere = ShareObservation(added=0, total=0)
    recent = sessions[-(RECENT_WINDOW + 1) :]
    for previous, day in pairwise(recent):
        if day not in low_distances or day not in shares or previous not in shares:
            continue
        group = near_low if low_distances[day] <= NEAR_LOW_PCT else elsewhere
        group["total"] += 1
        group["added"] += shares[day] > shares[previous]
    return {
        "date": today,
        "shares": current,
        "changes": changes,
        "distance_from_low_pct": low_distances.get(today),
        "share_additions_near_low": near_low,
        "share_additions_elsewhere": elsewhere,
    }
