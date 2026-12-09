import json
from calendar import monthrange
from datetime import date
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any

from .models import DataUnavailable
from .morning import MORNING_ETFS

# Max daily shares published by SSE/SZSE during 2025.
REFERENCE_SHARES_2025 = {
    "510300": {"shares": 97_511_887_700, "date": "2025-04-21"},
    "510310": {"shares": 70_039_544_000, "date": "2025-04-21"},
    "510330": {"shares": 49_012_449_800, "date": "2025-04-18"},
    "159919": {"shares": 42_662_916_676, "date": "2025-04-21"},
    "510050": {"shares": 61_081_866_800, "date": "2025-04-21"},
    "510180": {"shares": 5_882_057_700, "date": "2025-01-21"},
    "510500": {"shares": 19_605_368_600, "date": "2025-04-18"},
    "512500": {"shares": 4_582_408_800, "date": "2025-02-10"},
    "512100": {"shares": 26_673_217_600, "date": "2025-04-23"},
    "159915": {"shares": 45_576_454_936, "date": "2025-04-09"},
    "588080": {"shares": 62_791_628_100, "date": "2025-07-23"},
}

# 2025-12-31 annual-report holders, in shares: Huijin Investment, Huijin Asset
# Management, and its explicitly named mandates. None means absent from the
# disclosed holders, not zero. The cross-fund compilation rounds to 100 shares.
# https://fund.10jqka.com.cn/20260423/c676225397.shtml
HUIJIN_DISCLOSED_HOLDINGS_2025 = {
    "510300": (35_654_598_859, 37_858_474_974, None),
    "510310": (27_355_388_800, 28_538_696_700, 254_000_100),
    "510330": (20_937_230_600, 21_090_791_700, None),
    "159919": (19_543_686_900, 15_954_808_100, None),
    "510050": (28_791_513_900, 19_967_517_900, None),
    "510180": (5_231_571_000, None, None),
    "510500": (8_235_101_600, 5_981_977_500, 190_080_600),
    "512500": (2_050_885_600, None, 803_000_000),
    "512100": (8_956_692_300, 13_212_186_800, None),
    "159915": (11_362_962_900, 5_656_821_300, None),
    "588080": (11_806_564_600, 9_800_143_800, None),
}

# Fund totals on 2025-12-31. Exchange observations supply the totals except for
# 510300, for which the annual report supplies full precision.
HUIJIN_TOTAL_SHARES_2025 = {
    "510300": 88_829_587_690,
    "510310": 65_853_644_000,
    "510330": 47_424_849_800,
    "159919": 40_818_816_676,
    "510050": 56_664_666_800,
    "510180": 5_691_057_700,
    "510500": 19_064_568_600,
    "512500": 4_340_008_800,
    "512100": 25_651_217_600,
    "159915": 31_502_454_936,
    "588080": 51_511_628_100,
}
HUIJIN_ANNUAL_BASELINES = (
    ("2025-12-31", "2026-04-01", HUIJIN_DISCLOSED_HOLDINGS_2025, HUIJIN_TOTAL_SHARES_2025),
)
HUIJIN_SHARE_CHANGE_THRESHOLD = 500_000_000
HUIJIN_LARGE_CHANGE_PCT = 90
HUIJIN_SMALL_CHANGE_PCT = 20
HUIJIN_STATE_VERSION = 1
HUIJIN_STATE_NAME = "huijin-holdings-state.json"
HUIJIN_TREND_YEARS = 3
# Record verified effective dates in exchange share units. None blocks a known
# discontinuity until its conversion ratio has been verified.
HUIJIN_SHARE_CONVERSIONS: dict[str, dict[str, Fraction | None]] = {}


def huijin_trend_start(end: str) -> str:
    day = date.fromisoformat(end)
    year = day.year - HUIJIN_TREND_YEARS
    last_day = monthrange(year, day.month)[1]
    return day.replace(year=year, day=min(day.day, last_day)).isoformat()


def load_huijin_state(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text())
        checkpoints = payload["etfs"]
        if payload["version"] != HUIJIN_STATE_VERSION or not isinstance(checkpoints, dict):
            raise ValueError("unsupported checkpoint schema")
        for checkpoint in checkpoints.values():
            if (
                type(checkpoint["shares"]) is not int
                or checkpoint["shares"] <= 0
                or (checkpoint["change"] is not None and type(checkpoint["change"]) is not int)
                or Fraction(checkpoint["baseline_shares_adjusted"]) <= 0
                or not isinstance(checkpoint["basis"], str)
            ):
                raise ValueError("invalid ETF checkpoint")
            date.fromisoformat(checkpoint["date"])
            Fraction(checkpoint["estimate"])
        return checkpoints
    except (OSError, KeyError, TypeError, ValueError, ZeroDivisionError) as error:
        raise DataUnavailable(f"Invalid Huijin state {path}: {error}") from error


def holding_baselines(report_date: str) -> dict[str, dict[str, Any]]:
    baselines = {}
    for day, available, accounts, totals in sorted(HUIJIN_ANNUAL_BASELINES):
        if available > report_date:
            continue
        for code, holders in accounts.items():
            baselines[code] = {
                "date": day,
                "holders": holders,
                "total": totals.get(code),
                "named": sum(shares or 0 for shares in holders),
            }
    return baselines


def holding_checkpoint(
    code: str, baseline: dict[str, Any], saved: dict[str, Any] | None, target: str
) -> dict[str, Any]:
    basis = sha256(json.dumps(
        [
            baseline["date"], baseline["total"], baseline["named"],
            HUIJIN_SHARE_CHANGE_THRESHOLD, HUIJIN_LARGE_CHANGE_PCT, HUIJIN_SMALL_CHANGE_PCT,
            sorted((day, str(ratio)) for day, ratio in HUIJIN_SHARE_CONVERSIONS.get(code, {}).items()),
        ],
        separators=(",", ":"),
    ).encode()).hexdigest()
    if (
        saved is not None and saved["basis"] == basis and "history" in saved
        and baseline["date"] <= saved["date"] <= target
    ):
        return saved.copy()
    history = {
        day: point for day, point in (saved or {}).get("history", {}).items()
        if day < baseline["date"]
    }
    history[baseline["date"]] = [baseline["total"], baseline["named"]]
    return {
        "basis": basis,
        "date": baseline["date"],
        "shares": baseline["total"],
        "change": None,
        "estimate": str(baseline["named"]),
        "baseline_shares_adjusted": str(baseline["named"]),
        "history": history,
    }


def huijin_reported_estimate(estimate: Fraction, total: int, ownership: Fraction) -> Fraction:
    return estimate if 0 <= estimate <= total else total * ownership


def advance_holding(
    checkpoint: dict[str, Any], sessions: list[str], observations: dict[str, int],
    conversions: dict[str, Fraction | None], *, ownership: Fraction | None = None,
) -> tuple[dict[str, Any], str | None]:
    current = checkpoint.copy()
    if ownership is not None:
        current["history"] = checkpoint["history"].copy()
    estimate = Fraction(current["estimate"])
    adjusted_base = Fraction(current["baseline_shares_adjusted"])
    status = None
    for day in sessions:
        if day <= current["date"]:
            continue
        shares = observations.get(day)
        if shares is None:
            status = f"待补 {day} 份额"
            break
        ratio = conversions.get(day, Fraction(1))
        if ratio is None:
            status = f"{day} 份额折算待核对"
            break
        change = shares - current["shares"] * ratio
        contribution_pct = (
            HUIJIN_LARGE_CHANGE_PCT
            if abs(change) > HUIJIN_SHARE_CHANGE_THRESHOLD
            else HUIJIN_SMALL_CHANGE_PCT
        )
        estimate = estimate * ratio + change * Fraction(contribution_pct, 100)
        adjusted_base *= ratio
        current.update(
            date=day,
            shares=shares,
            change=int(change) if change.denominator == 1 else None,
            estimate=str(estimate),
            baseline_shares_adjusted=str(adjusted_base),
        )
        if ownership is not None:
            current["history"][day] = [
                shares, float(huijin_reported_estimate(estimate, shares, ownership)),
            ]
    return current, status


def position_rows(
    etf_rows: list[dict[str, Any]],
    peak_shares: dict[str, int],
    peak_dates: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    peak_dates = peak_dates or {}
    rows = []
    for etf in etf_rows:
        shares = etf["shares"]
        peak = peak_shares.get(etf["code"])
        position_pct = shares / peak * 100 if shares is not None and peak else None
        gap_shares = max(peak - shares, 0) if shares is not None and peak else None
        gap_pct = gap_shares / peak * 100 if gap_shares is not None and peak else None
        if position_pct is None:
            status = "数据不足"
        elif position_pct >= 100:
            status = "已超过去年高点"
        elif gap_pct <= 20:
            status = "接近去年高点"
        else:
            status = "仍在追赶"
        rows.append(
            {
                **etf,
                "name": MORNING_ETFS[etf["code"]]["name"],
                "peak_shares": peak,
                "peak_date": peak_dates.get(etf["code"]),
                "position_pct": position_pct,
                "gap_shares": gap_shares,
                "gap_pct": gap_pct,
                "status": status,
            }
        )
    return rows


def position_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    current = [row["shares"] for row in rows if row["shares"] is not None]
    peaks = [row["peak_shares"] for row in rows if row["peak_shares"] is not None]
    changes = [row["change"] for row in rows if row["change"] is not None]
    current_total = sum(current)
    peak_total = sum(peaks)
    position_pct = (
        current_total / peak_total * 100 if current_total and peak_total else None
    )
    gap_total = (
        max(peak_total - current_total, 0) if current_total and peak_total else None
    )
    gap_pct = (
        gap_total / peak_total * 100 if gap_total is not None and peak_total else None
    )
    leader = max(
        (row for row in rows if row["change"] is not None),
        key=lambda row: abs(row["change"]),
        default=None,
    )
    return {
        "current_shares": current_total if current else None,
        "change": sum(changes) if changes else None,
        "peak_shares": peak_total if peaks else None,
        "position_pct": position_pct,
        "gap_shares": gap_total,
        "gap_pct": gap_pct,
        "covered": len(current),
        "total": len(rows),
        "above_peak": sum(
            row["position_pct"] is not None and row["position_pct"] >= 100
            for row in rows
        ),
        "leader": leader,
    }
