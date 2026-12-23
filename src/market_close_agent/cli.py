import argparse
import json
import logging
import math
import re
import sqlite3
from contextlib import ExitStack, closing
from datetime import date
from functools import partial
from pathlib import Path

from .global_valuation import global_valuation_report
from .graph import State, build_graph
from .huijin import (
    HUIJIN_STATE_NAME,
    HUIJIN_STATE_VERSION,
    holding_baselines,
    holding_checkpoint,
    load_huijin_state,
)
from .market_analysis import (
    copper_oil_report,
    csi1000_pb_report,
    hsi_pb_report,
    market_analysis_report,
)
from .daily_analysis import daily_market_analysis
from .futures_report import futures_report
from .industry_momentum import industry_report
from .margin_analysis import margin_report
from .models import DataUnavailable
from .outputs import (
    buffett_report,
    daily_report,
    huijin_report,
    morning_report,
    prune_reports,
    volume_chart,
    write_bytes,
)
from .providers import HISTORY_SOURCES, MARKET_SOURCES, Providers, Requests
from .service import MarketService, local_now
from .store import Store

LOG = logging.getLogger(__name__)


def parse_sources(value: str, choices: tuple[str, ...]) -> tuple[str, ...]:
    sources = tuple(part.strip().lower() for part in value.split(","))
    if len(sources) != len(set(sources)) or not set(sources) <= set(choices):
        raise argparse.ArgumentTypeError(
            f"expected a comma-separated order from {', '.join(choices)}"
        )
    return sources


def parse_symbol(value: str) -> str:
    symbol = value.strip().lower()
    if not re.fullmatch(r"(?:sh|sz|bj)[0-9]{6}", symbol):
        raise argparse.ArgumentTypeError(
            "expected an exchange prefix and six digits, such as sh600000"
        )
    return symbol


def parse_interval(value: str) -> float:
    interval = float(value)
    if not math.isfinite(interval) or interval < 0.5:
        raise argparse.ArgumentTypeError(
            "request interval must be finite and at least 0.5 seconds"
        )
    return interval


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        description="A-share closing reports and volume charts"
    )
    cli.add_argument("--state-dir", type=Path, default=Path(".state"))
    cli.add_argument(
        "--huijin-state", type=Path,
        help="Huijin checkpoint to read and update (default: state directory, seeded from data/)",
    )
    cli.add_argument(
        "--request-interval", type=parse_interval, default=1.0, metavar="SECONDS"
    )
    cli.add_argument(
        "--market-sources",
        type=lambda value: parse_sources(value, MARKET_SOURCES),
        default=MARKET_SOURCES,
        metavar="ORDER",
    )
    cli.add_argument(
        "--history-sources",
        type=lambda value: parse_sources(value, HISTORY_SOURCES),
        default=HISTORY_SOURCES,
        metavar="ORDER",
    )
    subcommands = cli.add_subparsers(dest="task", required=True)
    daily = subcommands.add_parser(
        "daily", help="write the WeChat-ready HTML closing report, Markdown, and JSON"
    )
    daily.add_argument(
        "--date",
        type=date.fromisoformat,
        help="ISO 8601 date (default: today in Shanghai)",
    )
    daily.add_argument(
        "--watch", nargs="+", type=parse_symbol, default=[], metavar="SYMBOL"
    )
    daily.add_argument(
        "--refresh",
        action="store_true",
        help="refetch today's snapshot and price limits",
    )
    subcommands.add_parser(
        "morning", help="write the global-market and ETF morning report"
    )
    subcommands.add_parser(
        "huijin", help="write the Huijin ETF holding estimate report as HTML"
    )
    subcommands.add_parser(
        "buffett", help="write the standalone Buffett indicator feature as HTML"
    )
    analysis = subcommands.add_parser(
        "market-analysis", help="write market analysis charts and commentary"
    )
    analysis.add_argument(
        "--chart",
        choices=(
            "equity-bond-spread",
            "copper-oil-csi300",
            "csi1000-pb",
            "hsi-pb",
            "margin-balance",
            "global-valuation",
            "all",
        ),
        default="equity-bond-spread",
        help="choose a report, or 'all' to generate every report",
    )
    analysis.add_argument(
        "--end", type=date.fromisoformat, help="last requested date (default: today in Shanghai)"
    )
    analysis.add_argument(
        "--valuation-file", type=Path, help="use this MSCI snapshot for global-valuation"
    )
    industry = subcommands.add_parser(
        "industry-momentum", help="rank SW level-1 sectors over 5, 10 and 20 trading sessions"
    )
    industry.add_argument("--end", type=date.fromisoformat, help="cutoff date (YYYY-MM-DD)")
    futures = subcommands.add_parser(
        "futures", help="write the IH/IF/IC/IM position report as HTML"
    )
    futures.add_argument(
        "--date",
        type=date.fromisoformat,
        help="ISO 8601 date (default: latest completed session)",
    )
    futures.add_argument(
        "--refresh",
        action="store_true",
        help="refetch the report day's CFFEX rankings",
    )
    volume = subcommands.add_parser("volume", help="write a volume chart and CSV")
    volume.add_argument(
        "--symbol", type=parse_symbol, help="omit to use cached market snapshots"
    )
    volume.add_argument(
        "--days", type=int, choices=range(1, 121), default=10, metavar="N"
    )
    volume.add_argument(
        "--end", type=date.fromisoformat, help="end date inclusive, as YYYY-MM-DD"
    )
    return cli


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    now = local_now()
    LOG.info("Starting %s task at %s", args.task, now.isoformat())
    store = Store(args.state_dir / "market.sqlite3")
    transport = Requests(store, args.request_interval)
    checkpoint_lock = ExitStack()
    try:
        directory = args.state_dir / "reports"
        if args.task == "market-analysis":
            reports = {
                "equity-bond-spread": market_analysis_report,
                "copper-oil-csi300": copper_oil_report,
                "csi1000-pb": csi1000_pb_report,
                "hsi-pb": hsi_pb_report,
                "margin-balance": margin_report,
                "global-valuation": partial(global_valuation_report, snapshot=args.valuation_file),
            }
            charts = tuple(reports) if args.chart == "all" else (args.chart,)
            sections: list[str] | None = [] if args.chart == "all" else None
            end = args.end or now.date()
            errors = []
            for chart in charts:
                try:
                    for path in reports[chart](directory, transport, end, sections=sections):
                        print(path.resolve())
                except (DataUnavailable, OSError) as error:
                    errors.append(f"{chart}: {error}")
            if sections:
                path = directory / f"market-analysis-{end}.md"
                write_bytes(path, ("\n\n---\n\n".join(sections) + "\n").encode("utf-8"))
                print(path.resolve())
            if errors:
                raise DataUnavailable("\n".join(errors))
            return 0
        checkpoint_path = None
        checkpoints = {}
        if args.task in ("morning", "huijin"):
            checkpoint_path = args.huijin_state or (args.state_dir / HUIJIN_STATE_NAME)
            checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
            # A separate database keeps this lock independent of market-cache writes.
            lock = checkpoint_lock.enter_context(
                closing(sqlite3.connect(checkpoint_path.with_suffix(".lock"), timeout=30))
            )
            lock.execute("BEGIN IMMEDIATE")
            if args.huijin_state is None:
                checkpoints = load_huijin_state(Path("data") / HUIJIN_STATE_NAME)
            today = now.date().isoformat()
            active_bases = {
                code: holding_checkpoint(code, baseline, None, today)["basis"]
                for code, baseline in holding_baselines(today).items()
            }
            for code, saved in load_huijin_state(checkpoint_path).items():
                seed = checkpoints.get(code)
                basis = active_bases.get(code)
                if seed is None or (saved["basis"] == basis, "history" in saved, saved["date"]) >= (
                    seed["basis"] == basis, "history" in seed, seed["date"],
                ):
                    checkpoints[code] = saved
        service = MarketService(
            store, Providers(transport), args.market_sources, args.history_sources, checkpoints
        )
        if args.task == "industry-momentum":
            for path in industry_report(directory, service, transport, now, args.end):
                print(path.resolve())
            return 0
        if args.task == "futures":
            for path in futures_report(directory, service, now, args.date, args.refresh):
                print(path.resolve())
            return 0
        graph = build_graph(service)
        state = State(task=args.task, now=now)
        if args.task == "daily":
            state.update(
                day=args.date or now.date(),
                watchlist=list(dict.fromkeys(args.watch)),
                refresh=args.refresh,
            )
        elif args.task == "volume":
            state.update(symbol=args.symbol, days=args.days)
            if args.end is not None:
                state["day"] = args.end
        result = graph.invoke(state)["result"]
        if args.task == "daily":
            LOG.info("Loading market analysis charts")
            result["market_analysis"] = daily_market_analysis(
                transport,
                date.fromisoformat(result["trade_date"]),
                store=store,
                directory=directory,
            )
            LOG.info("Writing daily report files")
            paths = daily_report(directory, result)
            removed = prune_reports(
                directory, date.fromisoformat(result["trade_date"]), ("daily",), 2
            )
            LOG.info("Daily report files completed")
        elif args.task == "morning":
            LOG.info("Writing morning report files")
            paths = morning_report(directory, result)
            removed = prune_reports(
                directory, date.fromisoformat(result["report_date"]), ("morning",), 2
            )
            LOG.info("Morning report files completed")
        elif args.task == "huijin":
            LOG.info("Writing Huijin ETF holding estimate report")
            paths = huijin_report(directory, result)
            removed = prune_reports(
                directory, date.fromisoformat(result["report_date"]), ("huijin",), 2
            )
            LOG.info("Huijin report completed")
        elif args.task == "buffett":
            paths = buffett_report(directory, result)
        else:
            LOG.info("Writing volume chart and CSV")
            paths = volume_chart(directory, result["symbol"], result["points"])
            observed = sum(
                point["volume_shares"] is not None for point in result["points"]
            )
            if observed != len(result["points"]):
                LOG.warning(
                    "Volume chart has %s of %s sessions",
                    observed,
                    len(result["points"]),
                )
        for path in paths:
            print(path.resolve())
        if args.task in ("daily", "morning", "huijin") and removed:
            LOG.info("Removed %s report files older than two days", len(removed))
        if checkpoint_path is not None and checkpoints:
            content = json.dumps(
                {"version": HUIJIN_STATE_VERSION, "etfs": checkpoints},
                ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False,
            ) + "\n"
            if not checkpoint_path.exists() or checkpoint_path.read_text() != content:
                write_bytes(checkpoint_path, content.encode())
                LOG.info("Saved Huijin ETF checkpoints to %s", checkpoint_path)
        LOG.info("Completed %s task", args.task)
        return 0
    except (DataUnavailable, OSError, sqlite3.Error) as error:
        cli.exit(1, f"错误：{error}\n")
    finally:
        checkpoint_lock.close()
        transport.close()


if __name__ == "__main__":
    raise SystemExit(main())
