# stock-scanner — Hermes Agent Plugin

Daily stock opportunity scanner. Filters a universe of tickers using
quantstats risk metrics, then identifies entry/exit points using a
polynomial trend with adaptive volatility bands.

## Install

```bash
hermes plugins install noticiaaiia-lang/primeiro --enable
```

Hermes will clone the repo, install Python dependencies (yfinance,
quantstats, pandas, numpy, pyarrow) into its venv, register the
tools, and enable the plugin.

After installation, restart the gateway from the dashboard.

## What it provides

### Tools (callable by the LLM)

- `quant_scan(universe, top_n)` — ranks a CSV universe of tickers
  by Sharpe/Sortino/Calmar/MaxDD.
- `curve_scan(tickers, lookback_days, sigma_threshold)` — computes
  z-score against a fitted polynomial trend with adaptive volatility
  bands.
- `pipeline_run(universe, quant_top_n, final_n)` — runs the full
  pipeline: quant → curve → final picks scored by combined ranking.

### Slash command

```
/scan etf_br       # scan the ETF BR universe
/scan stocks_us    # scan the US stocks universe
```

### Universes

CSV files under `universes/`, one ticker per line with header `ticker`.

Already included:

- `etf_br.csv` — 100 B3-listed ETFs

To add more, drop CSVs in `universes/` and they become available
immediately as `/scan <name>`.

## Methodology notes

- **No look-ahead bias**: trend is fitted with all data up to T, signal
  evaluated at T.
- **Adaptive volatility bands**: rolling 60-day residual standard
  deviation instead of a global σ. Periods of high vol have wider bands.
- **Log-price fit**: residuals are well-behaved and z-scores are
  comparable across assets at different price levels.
- **Combined ranking**: 60% weight on risk-adjusted metrics, 40% on
  signal strength. Filters value traps and momentum-without-fundamentals.

## Limitations

This is a **screening tool**, not investment advice. It does not consider:

- Corporate events (earnings, splits, dividends)
- News or sector catalysts
- Liquidity at the time of execution
- Your personal risk profile

Always verify before acting on signals.

## License

Apache 2.0
