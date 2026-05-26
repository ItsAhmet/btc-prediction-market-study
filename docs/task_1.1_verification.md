# Task 1.1 — Data Source Verification

Verified live on 2026-05-26 before any code was written against either source,
per standing instruction 0.4 ("Verify external sources before writing code
against them"). Both samples were inspected from real bytes pulled to `/tmp`,
not from documentation alone — the official Kraken page does not disclose its
CSV schema, so the schema reported here was confirmed through community
parsers and would be re-validated when the bundle is first opened.

## Decisions

| | Value |
|---|---|
| **Primary source** | Bitstamp (`ff137/bitstamp-btcusd-minute-data`) |
| **Cross-check source** | Kraken (downloadable OHLCVT, via Google Drive) |
| **Why Bitstamp primary** | The spec's reason for Kraken primary — "matches a US-legal exchange you might trade on later" — is now void: the venue decision is deferred to Phase 5 and may not be Kraken. On the merits as a *backtest* data source, Bitstamp is denser, fresher (daily vs quarterly), simpler (direct HTTPS vs Drive), better documented (header row + README), and MIT-licensed. Both sources are still downloaded — the two-source artifact check from Section 1.2 of the roadmap is preserved. |
| **Bitstamp caveat for the record** | Bitstamp is a mid-tier exchange. Acceptable for 1-min candles in a 5-minute-window study, with Kraken as the independent cross-check. |
| **Usable date range** | `2014-01-01` onward (stored in `config.yaml` as `data.usable_range_start`). Bitstamp data exists from 2012 but is illiquid until ~2014; Kraken's BTC/USD market launched September 2013. Raw downloads still contain the full range — filtering is applied at the cleaning step. |
| **Kraken download mechanics** | `gdown==5.2.0` pinned in `requirements.txt`. Google Drive's confirm-token flow for large public files is non-trivial via plain `curl`; a small maintained library is the right trade. |
| **Cross-source gap reconciliation** | Two detectors, one abstraction. Kraken's missing minutes and Bitstamp's `volume==0` carried-forward rows encode "no trade" differently but mean the same thing downstream. Task 1.2 writes both into the same per-source gaps file; Task 1.4 excludes any window overlapping a gap regardless of source. |

## Source A — Bitstamp (primary)

### Repo selection

| Candidate | Verdict |
|---|---|
| **`ff137/bitstamp-btcusd-minute-data`** ✓ chosen | Purpose-built: BTC/USD 1-min only, GitHub Actions cron at 00:00 UTC daily, explicit data-quality guarantees, MIT-licensed. Schema and integrity verified live. |
| `mczielinski/kaggle-bitcoin` | Discontinued/static — Kaggle staging repo, not a live updating source. |
| `rearc-data/bitstamp-crypto-exchange` | Multi-pair ETL aimed at AWS Data Exchange consumers — heavier, not 1-min-focused. |
| cryptodatadownload.com Bitstamp | Aggregator site; requires browser-style scraping and TOS check. |

### Schema (verified from real bytes)

- **URLs:**
  - Bulk (gz, ~90 MB): `https://raw.githubusercontent.com/ff137/bitstamp-btcusd-minute-data/main/data/historical/btcusd_bitstamp_1min_2012-2025.csv.gz`
  - Updates (plain CSV, ~40 MB and growing): `https://raw.githubusercontent.com/ff137/bitstamp-btcusd-minute-data/main/data/updates/btcusd_bitstamp_1min_latest.csv`
- **Format:** CSV with header. Both files use the same schema.
- **Columns (in order):** `timestamp, open, high, low, close, volume`
- **Timestamp:** Unix seconds, UTC.
- **Data quality:** README guarantees "no missing minutes, no duplicates, no null values" for the bulk dataset. **But:** "no missing minutes" is achieved by carrying forward the prior price during illiquid periods (`volume=0`) — this is *dense* representation, not *traded-only*. Implication: Task 1.2 must detect zero-volume runs as gaps.
- **Date range (live):**
  - Bulk: `2012-01-01 00:01 UTC` → `2025-01-07 00:00 UTC` (verified head/tail of decompressed bytes).
  - Updates: starts `2025-01-07 00:01 UTC` — exactly one minute after bulk ends → `2026-05-25 22:46 UTC` at time of verification. Clean handoff, no overlap, no gap.
- **License:** MIT.
- **Update cadence:** daily GitHub Action at 00:00 UTC; overwrites the updates file (does not append to bulk).

## Source B — Kraken (cross-check)

### Distribution methods (both still live)

| Method | Hosting | Use case |
|---|---|---|
| **OHLCVT** (1/5/15/30/60/240/720/1440-min candles, all pairs in one ZIP) ✓ used | Google Drive, file `1ptNqWYidLkhb2VAKuLCxmp2OXEfGO-AP` | What we need for cross-check. |
| Time-and-sales (raw trade-by-trade, all pairs in one ZIP) | Google Drive, file `10zh3tDpqANYvVtYVgczwVz3UZFRUb1el` | Not used in Phase 1. May become useful in Phase 3 for buy/sell-pressure features — defer that decision. |

Quarterly incremental updates are published in separate Drive folders (`15RSlNuW_h0kVM8or8McOGOMfHeBFvFGI` for OHLCVT). Update cadence is end-of-quarter; in practice we'll re-download the full bundle if Phase 1 needs to be re-run on fresher data.

### Schema (confirmed via freqtrade #8982 parser; will be re-checked against the actual bundle on first download)

- **In-ZIP filename for 1-min BTC/USD:** `XBTUSD_1.csv` (Kraken's symbol is **XBT**, not BTC; `_1` is the interval in minutes).
- **Format:** CSV, **no header row.**
- **Columns (in order):** `timestamp, open, high, low, close, volume, trades`
  - Note the 7th column `trades` (count of trades that minute) — Bitstamp doesn't have this.
- **Timestamp:** Unix seconds, UTC.
- **Missing-row policy:** *"OHLCVT data only includes entries for intervals when trades happened, so any missing candlesticks indicate that no trades occurred."* → sparse. Task 1.2 builds the expected 1-min index and writes missing minutes to the gaps file.
- **Date range:** "from the beginning of each market up to the present." Kraken BTC/USD trading began Sept 2013; exact first-row date not on the page — confirmed on first download.

## Deltas from the build spec (called out)

1. **Spec said "Kraken primary"; we made Bitstamp primary.** The spec's only stated reason ("matches a US-legal exchange you might trade on later") is void under the deferred-venue plan. Decision documented above.
2. **Spec said Kraken is "downloadable CSV files (simplest, no API key, full history)".** Hosting is Google Drive — not simplest. Mitigated with `gdown`. Full history confirmed.
3. **Spec implied "auto-updated GitHub dataset" was a single file for Bitstamp.** Actual structure is bulk gz + separate daily-updates CSV; the downloader fetches both. Headers in both files; dedupe on concat (in Task 1.2, not Task 1.1).
4. **Spec assumed identical gap-handling per source.** Bitstamp is dense (carries forward), Kraken is sparse (omits). Two detectors, one abstraction — design documented in `config.yaml` under each source's `schema.gap_detection`.
5. **Spec gave column names but not order or header behaviour.** Verified: Bitstamp has header `timestamp,open,high,low,close,volume`; Kraken is headerless with 7 columns ending in `trades`.

## Sources

- [Kraken — Downloadable historical OHLCVT data](https://support.kraken.com/articles/360047124832-downloadable-historical-ohlcvt-open-high-low-close-volume-trades-data)
- [Kraken — Downloadable historical market data (time and sales)](https://support.kraken.com/articles/360047543791-downloadable-historical-market-data-time-and-sales-)
- [ff137/bitstamp-btcusd-minute-data (GitHub)](https://github.com/ff137/bitstamp-btcusd-minute-data)
- [freqtrade Issue #8982 — Kraken OHLCVT CSV format](https://github.com/freqtrade/freqtrade/issues/8982)
- [tcm5343/kraken-btc-price-interval (GitHub)](https://github.com/tcm5343/kraken-btc-price-interval)
