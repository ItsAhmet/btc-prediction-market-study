# btc-predictor

Research-only feasibility study: can short-term (5-minute) Bitcoin direction
be predicted well enough — *after* spread and fees — to profit on a "BTC Up or
Down" prediction market?

**Status:** Task 0 + Task 0.5 (Project Setup + config schema/pinning) complete.
Awaiting human review before Task 1.1 (Data Download).

**Scope:** Phases 1–3 of the build spec only. No trading, no paper trading, no
order placement, no exchange authentication, no account creation. All data
sources used are public and read-only.

## Companion documents

Located one directory up (`../`):

- `btc_project_brief.docx` — what we are testing, in plain English
- `btc_project_roadmap.docx` — phase-by-phase plan with gates
- `btc_build_spec.docx` — the implementation spec this code is built from.
  **Read Section 0.4 first.** Those standing instructions apply to every
  change in this repo.

## Environment

- **Python:** 3.13.x recommended; 3.11+ required (per spec Section 0).
- **Dependencies:** pinned exactly in `requirements.txt`. Do not float
  versions — Section 0.3 demands reproducibility.

```sh
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Layout

```
btc-predictor/
  data/
    raw/        # downloaded files, never edited (gitignored)
    clean/      # cleaned parquet files (gitignored)
    windows/    # reconstructed 5-min window tables (gitignored)
  src/
    data_pipeline/   # download, clean, reconstruct
    backtest/        # engine, costs, metrics
    strategies/      # signal definitions
    model/           # Phase 3 ML code
  notebooks/    # exploration only
  results/      # reports, charts, ledgers (gitignored)
  tests/        # pytest sanity checks
  config.yaml   # all parameters live here
  requirements.txt
  README.md
```

## Standing instructions (excerpt from spec 0.4 — non-negotiable)

1. **Verify external sources before coding against them.** Never write a
   parser or API client from assumption. Fetch a sample first and inspect the
   real, current format. Source names in the spec are a starting point, not a
   guarantee. If a source has changed or is unavailable, stop and report
   rather than guessing or silently substituting.
2. **Strategy and model code reads windows ONLY through `visible_data()`.** Do
   not modify, bypass, or weaken this function. If something seems to require
   future data, stop and flag it — it is a bug by definition.
3. **Treat a too-good backtest as a bug.** First hypothesis is a data leak or
   a costing error. Investigate before celebrating.
4. **Validate as you go.** Each gate's checks are real, executable tests
   written alongside the code they verify — never retroactively, never
   stubbed to pass.
5. **Respect the gates.** Do not start the next phase until the previous gate
   passes. Tag the git commit at each gate (`gate-1-passed`, etc.).
6. **Phases 4–5 are out of scope.** No paper-trading code, no live-trading
   code, no order placement, no exchange authentication. If a task seems to
   call for any of these, stop and flag it.
7. **When in doubt, stop and ask.** A wrong assumption that survives into the
   backtester silently invalidates every later result.

## Build order

See `../btc_build_spec.docx` — Appendix: Build Order Summary. Build top to
bottom; never skip.

## Bootstrap notes (Task 0.5)

- `config.yaml` defines the full key structure up front. Tasks may set values
  for keys they own but **must not** invent new top-level sections without
  updating this file. Placeholder values are flagged inline.
- `walk_forward.*` keys are reserved as placeholders only. Values are set in
  Task 3.2 and only if Gate 2 passes.
- `costs.calibrated.inclusion` is a placeholder inclusion rule for which
  Polymarket markets enter the cost calibration (Task 1.6 Model B). It must
  be reviewed against the actual observed distribution and every excluded
  market must be logged.
