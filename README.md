# Market Close Agent

A local, manually triggered A-share closing workflow built with Python, LangGraph, and SQLite. It produces a fixed daily report and runs volume analyses on demand.

## Quick start

Run from this directory with uv and Python 3.12.

```sh
uv sync --locked --python 3.12
uv run --locked market-close daily --watch sh600000 sz000001
uv run --locked market-close morning
uv run --locked market-close huijin
uv run --locked market-close buffett
uv run --locked market-close market-analysis
uv run --locked market-close market-analysis --chart copper-oil-csi300
uv run --locked market-close market-analysis --chart csi1000-pb
uv run --locked market-close market-analysis --chart hsi-pb
uv run --locked market-close market-analysis --chart margin-balance
uv run --locked market-close market-analysis --chart global-valuation
uv run --locked market-close market-analysis --chart all
uv run --locked market-close industry-momentum
uv run --locked market-close futures
uv run --locked market-close volume --symbol sh600000 --days 10
uv run --locked market-close volume --days 10
```

- Run `daily` on a trading day from 16:00 Asia/Shanghai. The Markdown summary lists market turnover in trillions of yuan, the change from the preceding session, the median return, and closing breadth and limit counts in one sentence. The optional `--watch` list adds stock rows. Re-running for the same date reuses the SQLite snapshot and verified limit counts. Use `--refresh` for an amended close or `--date YYYY-MM-DD` to render a previously saved session.
- `volume --symbol` fetches dated, unadjusted daily bars. Omit `--symbol` to plot market volume from your saved snapshots. The chart covers the requested number of exchange sessions and marks missing observations. Use `--end YYYY-MM-DD` to change the end date.
- The state directory defaults to `.state/`. The database sits at `.state/market.sqlite3` and outputs at `.state/reports/`. Open `daily-YYYY-MM-DD.html` in a browser and click **复制正文** to paste the inline-styled article into the WeChat Official Accounts editor. The daily report also writes Markdown and JSON.
- Report files are ignored by Git and are not committed to the repository. Each `daily`, `morning`, or `huijin` run removes matching report files older than two calendar days.
- `morning` writes a global-market report with US indices, commodities, Bitcoin, FTSE China A50, crude oil, and exchange-published share changes for the configured broad-market ETFs.
- `huijin` writes a WeChat-ready HTML report with **复制正文** and a JSON archive. On a trading day it uses today's shares as soon as both exchanges have published all tracked ETFs. If any are missing, or today is a non-trading day, it selects the previous trading session for the whole sample. Rerunning the command checks for missing publications again. The HTML shows both the report date and the selected share date. Changes compare consecutive trading sessions. Exchange totals do not identify holders, so Huijin holdings are estimates. The JSON also compares fund shares with their 2025 highs.

### Featured data

- `buffett` writes `.state/reports/buffett-YYYY-MM-DD.html` for the latest completed A-share trading session. The standalone HTML includes the Buffett indicator, its calculation method, the historical chart when available, and the WeChat copy button. For a past session, the current ratio depends on an existing observation or a saved market snapshot.
- `market-analysis` writes a 1080 × 1920 PNG, a Markdown summary and a WeChat-ready HTML report in `.state/reports/`. The HTML embeds an article-width trend chart and includes the latest spread, key inputs, a model or local quantitative position interpretation, methodology, sources, a copy button and the risk notice. When no LLM is configured, the interpretation is explicitly labeled as local quantitative analysis. The chart shows ten years of daily CSI 300 earnings yield minus the ChinaBond 10-year government bond yield on the left axis (percentage points), with the Shanghai Composite close on the right axis (index points). It matches all three series by date and ends at the latest common session. Use `--end YYYY-MM-DD` for an earlier cutoff.
- `market-analysis --chart copper-oil-csi300` writes a five-year daily comparison of the LME copper cash settlement price divided by continuous Brent crude futures and the CSI 300 close. The ratio uses the right axis and CSI 300 uses the left axis. Only dates present in both commodity series and the CSI 300 series are plotted.
- `market-analysis --chart csi1000-pb` writes a CSI 1000 overall price-to-book chart and commentary. It uses Legulegu month-end observations and the latest available value for the current month, with horizontal lines at the 20th, 50th and 80th percentiles of the ten-year sample.
- `market-analysis --chart hsi-pb` plots the Hang Seng Index PB percentile history and reports the latest published PB and its ten-year percentile. The latest reading and the plotted history can have different end dates.
- `market-analysis --chart all` writes every chart and combines their summaries into one `market-analysis-YYYY-MM-DD.md`, named for the requested cutoff date.
- `market-analysis --chart global-valuation` renders a dated MSCI snapshot for major markets and seven ACWI sectors. It exports two PNGs, a Markdown summary and a JSON archive. By default it uses the bundled snapshot. Supply `--valuation-file PATH` to use a newer file in the same format as the JSON archive. All rows must come from the same valuation date.
- `market-analysis --chart margin-balance` compares five years of daily margin balances and their share of total A-share capitalization with the Shanghai Composite. Balances cover Shanghai, Shenzhen and Beijing, including Beijing from its margin-trading launch. Capitalization uses Legulegu's total A-share series in CNY 100 million, converted to CNY before computing the share. All three series use matching dates. Missing trading dates appear as gaps and are archived in JSON. Non-trading-date observations are never shifted to another date. Outputs include a two-panel PNG, Markdown and JSON. This chart is included in `--chart all`.
- `industry-momentum` ranks all 31 Shenwan level-1 price indices by cumulative return over 5, 10 and 20 trading sessions. Use `--end YYYY-MM-DD` for a historical cutoff. Before 16:00 Shanghai time it uses the previous session. Missing or inconsistent observations stop the report. Outputs in `.state/reports/` include HTML with embedded charts, Markdown, JSON with closing levels and four standalone Matplotlib PNGs, each 1080 × 1920 pixels.
- `futures` writes a mobile-readable HTML report for IH, IF, IC and IM, plus Markdown and JSON archives. The HTML uses inline styles and a **复制正文** button so it can be pasted into WeChat Official Accounts or Toutiao. Before 16:00 Shanghai time it uses the previous session. If the latest session's rankings are incomplete, it steps back to the latest complete session unless `--date` is set. Each variety has a three-year Matplotlib chart that plots CITIC Futures client net positions and other ranked members' net positions against the underlying index close. Historical CITIC seat names `中信期货` and `中信期货(经纪)` are included with `中信期货(代客)`. Charts are embedded in the HTML; standalone image files are not written. The first run fetches and caches about three years of daily CFFEX rankings, so later runs reuse SQLite.
- `daily` also includes the equity-bond spread, CSI 1000 PB, Hang Seng PB percentile, and copper-oil/CSI 300 trends. Daily reports draw compact charts directly from the data and embed them in HTML; JSON archives the plotted series and Markdown retains the commentary. Each analysis uses the report date as its cutoff. If the primary source has not published the report date, equivalent backup sources fill only the missing dates and keep the primary values on overlapping days. Index closes fall back from CSI to Tencent, Sina, Eastmoney, then the same-day close quote. ChinaBond 10-year yields fall back to Eastmoney, which matched the overlapping ChinaBond observations. CSI 300 rolling P/E stays on CSI data because other public P/E series use a different methodology. Successful results are cached in SQLite; when a later fetch fails, the report explicitly reuses the latest earlier successful observation instead of showing an unavailable notice. When no cached observation exists, the notice names the data-source failure. Standalone `market-analysis` charts and outputs are unchanged.

## Sources and coverage

- **Market snapshot** defaults to Tencent, with Eastmoney as fallback. The market universe is each feed's Shanghai, Shenzhen, and Beijing A-share list. Tencent omits rank timestamps, so the workflow checks the close and volume of two liquid symbols against dated quotes. Eastmoney provides timestamps on its quote rows. Coverage can differ between providers. Tencent's turnover field is reported in units of ten thousand yuan before conversion. Share volume can also differ slightly between the snapshot and dated bars because the feeds report different precision.
- **Stock history** defaults to Sina, Tencent, then Eastmoney via AKShare. Each chart uses one provider for its dated bars. Missing sessions remain empty, including gaps from suspension, listing date, or incomplete upstream history.
- **Trading sessions** come from the Sina Shanghai calendar. Cached coverage is reused and refreshed periodically. A date beyond published calendar coverage produces an error.
- **Previous-session totals** use the local snapshot for the preceding exchange session, with historical totals from the Tonghuashun All A (SH/SZ/BJ) index when that snapshot is missing. Historical totals are cached in SQLite.
- **Closing limit counts** compare each traded stock's close with its dated Tencent upper and lower limit prices. The counts cover ST and all boards in the snapshot. Stocks with no daily price limit do not contribute to either count. The report shows missing counts if the dated prices cannot be verified for all traded stocks. Older snapshots need closing limit counts that were verified and cached on their trade date.
- **Valuation anchors** use the CSI All Share Index as a proxy for all A shares, alongside CSI 300, CSI 500, CSI 1000, CSI 2000, and STAR 50. CSI supplies rolling P/E and dividend yield. If either metric has not been published for the report date, the report falls back to the preceding exchange session and identifies the actual observation date. The P/E percentile is the share of preceding daily readings at or below the reported value over the prior ten years. A shorter uninterrupted history is labeled with its first observation. Eastmoney supplies dated 10-year Treasury yields, using the preceding U.S. close. CFETS supplies the report date's USD/CNY central parity.
- **Stock groups** summarize traded stocks closing at or above CNY 100 and the smallest 400 traded stocks by total market capitalization. The microcap group uses capitalization available in the closing snapshot. Older snapshots without capitalization can be supplemented while the dated closing quotes remain current. Both groups report the median stock return.
- **Index futures** use the dated CFFEX rankings for IF, IC, IM, and IH, following the aggregation in the local `share_analytics` project. If the official CSV is unpublished or unreadable, the workflow retries the same day's ranking table through AKShare. The daily total sums published positions and changes across active contracts for CITIC Futures' client account and other ranked members. Historical ranking files label that CITIC seat as `中信期货`, `中信期货(经纪)`, or `中信期货(代客)`; all three names are treated as the same client account. A five-session table shows each futures product's net position and daily net change alongside the underlying index's close-to-close return. Missing observations remain visible and the next run retries missing ranking files. The standalone `futures` report uses the same ranking cache and aggregation, then adds the three-year net-position versus index charts.
- **Index returns** use Tencent real-time closes for seven benchmarks and the CSI intraday snapshot for CSI 2000. Tencent supplies their twenty-session history. CSI 2000 history comes from the official CSI series because Tencent and Sina do not publish that code. If the CSI intraday snapshot lacks the report-date close, CSI 2000 makes one cached Eastmoney daily-history fallback request with a ten-second minimum source interval and a persistent cooldown after rate limiting. Other index history falls back from Tencent to Sina and then the official CSI or CNI history. Eight benchmarks are ranked separately by the return from the close five or twenty exchange sessions earlier. Returns are price returns.
- **Morning markets** use Tencent for US indices, Sina for COMEX metals, FTSE China A50, NYMEX WTI, and Brent, and CoinGecko for Bitcoin with Binance as fallback. ETF shares use the Shanghai and Shenzhen exchange APIs and include the latest available observation date.
- **Broad-market ETF shares** are daily exchange-published outstanding shares for 11 selected ETFs, including four tracking CSI 300. The JSON report compares totals at one-, five-, and twenty-session intervals. A session is near a low when the benchmark closes within 3% of its trailing 60-session closing low, including that day's close. For each ETF, the JSON compares the frequency of day-over-day share increases on near-low and other sessions over the last 20 sessions, using dates with both required share counts and a valid low. Outstanding shares reflect all holders and can also change with splits or consolidations. Investor-specific holdings come from fund disclosures.

The advance/decline/unchanged counts and median use stocks with positive volume and a reported percentage change. The JSON includes the number of traded stocks with missing returns or turnover. Share volume and yuan turnover are reported as separate metrics.

Direct upstream requests are sequential and spaced one second apart per provider by default. Requests reuse a keep-alive session with a browser User-Agent. All Eastmoney sub-sources share one persisted limiter with serial access, a 1.5-to-2-second minimum interval, and conservative budgets of 40 requests per minute and 100 requests per five minutes. The CSI 2000 Eastmoney fallback has a ten-second minimum interval. A numeric or HTTP-date `Retry-After` is honored, with a persistent cooldown of at least 300 seconds after a rate-limit response or push2 disconnect. HTTP 500, 502, 503, and 504 responses retry up to three total attempts with exponential backoff and jitter, and every retry consumes the same request budget. Rate-limit responses and push2 disconnects are not retried automatically. These are client-side safety margins, not published Eastmoney quotas. An unavailable provider yields to the next configured source for that task. Stock history and calendar calls use AKShare, which manages its own internal requests. Configure routing and spacing through global flags placed before the subcommand.

The CLI emits INFO-level progress logs for each major daily-report phase, including report writing and older-report cleanup.

```sh
uv run --locked market-close --market-sources tencent,eastmoney --request-interval 2 daily
uv run --locked market-close --history-sources tencent,sina,eastmoney volume --symbol sz000001
```

## Adding LLM analysis

`build_graph(service, interpret=...)` accepts an optional callable that receives the structured daily report or volume result. Its text is returned in the graph state's `interpretation` field. The CLI calculates all metrics locally and runs without a model or credentials.

The equity-bond HTML report can add a model commentary through an OpenAI-compatible Chat Completions endpoint. Configure `MARKET_CLOSE_LLM_API_KEY`, `MARKET_CLOSE_LLM_MODEL` and optionally `MARKET_CLOSE_LLM_BASE_URL` (default `https://api.openai.com/v1`); `OPENAI_API_KEY` and `OPENAI_MODEL` are accepted as fallbacks. The prompt supplies only the calculated daily spread, historical percentile, median gap and underlying inputs. Model output that contains trading instructions is rejected, and network or format failures fall back to the labeled local quantitative interpretation.

## Verification

```sh
uv run --locked python -m unittest discover -s tests
```

Upstream references are [AKShare stock quote adapters](https://github.com/akfamily/akshare/tree/main/akshare/stock/quote), [Tonghuashun All A](https://q.10jqka.com.cn/thshy/detail/code/883957/), and [LangGraph StateGraph](https://reference.langchain.com/python/langgraph/graph/state/StateGraph).

## Scheduled reports

The GitHub Actions workflow runs at 08:30 UTC on weekdays, which is 16:30 Asia/Shanghai. It generates the daily report and uploads the Markdown, JSON, and HTML directly from `.state/reports/` as a workflow artifact. Generated reports are never committed or pushed to Git. The workflow restores and commits only the historical Buffett observations in `data/buffett-observations.json` for later runs.

The WeChat morning workflow runs at 06:00 Asia/Shanghai Monday through Friday. It uploads the HTML, Markdown, and JSON reports directly from `.state/reports/` as a workflow artifact; generated reports are never committed or pushed to Git. Open `morning-YYYY-MM-DD.html` from the downloaded artifact in a browser to copy the rendered article into the WeChat Official Accounts editor.

The morning and Huijin reports use named year-end holdings as the baseline. The HTML summary shows daily fund share changes, net creation or redemption, disclosed year-end ownership, and the estimated share count as a percentage of the named year-end holding. Missing sessions pause the affected ETF. Out-of-range estimates use a fallback value when the necessary disclosures are available. The workflow commits the historical ETF share checkpoints to `data/huijin-holdings-state.json`. Local runs seed from that file and save their progress in `.state/` outside report retention.

The initial checkpoint covers the 225 sessions through 2026-12-08. For the one-time Shanghai backfill, the [public ETF share archive](https://www.hongligu.com/national-team/etf) filled gaps in direct exchange responses and matched all 549 available direct observations. Shenzhen history was fetched from the exchange. Subsequent updates use the two exchange feeds.

The HTML reports include a trend of the estimated Huijin holdings and a dual-axis comparison of ETF total shares and the SSE Composite close. Both use a rolling window of up to three years with a complete ETF sample. The comparison pairs the share total and close on the same trading date. The PNG charts are embedded in the report.
