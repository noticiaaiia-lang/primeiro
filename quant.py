"""
quant.py — Métricas de risco-retorno para ranqueamento inicial.

Para cada ticker, calcula sobre uma janela móvel:
  - Sharpe ratio (anualizado)
  - Sortino ratio (anualizado)
  - Calmar ratio
  - Max drawdown
  - Volatilidade anualizada
  - Retorno total no período

Tudo calculado sobre dados até T (sem look-ahead).
"""

from __future__ import annotations

import logging
import warnings
from dataclasses import dataclass, asdict
from datetime import date
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from curva import fetch_prices, DEFAULT_CACHE_DIR  # reaproveita o cache

logger = logging.getLogger(__name__)


@dataclass
class QuantMetrics:
    ticker: str
    as_of: str
    n_obs: int
    total_return: float       # retorno acumulado no período (decimal: 0.15 = 15%)
    cagr: float               # taxa anualizada composta
    sharpe: float             # anualizado
    sortino: float            # anualizado
    calmar: float             # CAGR / |max_dd|
    max_dd: float             # negativo, ex: -0.32
    volatility: float         # anualizada
    composite_score: float    # score combinado para ranking

    def to_dict(self) -> dict:
        return asdict(self)


def _safe_div(a: float, b: float) -> float:
    if b == 0 or not np.isfinite(b):
        return 0.0
    return a / b


def compute_metrics(
    ticker: str,
    lookback_days: int = 365,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    prices: Optional[pd.DataFrame] = None,
    rf: float = 0.0,
) -> QuantMetrics:
    """Calcula métricas para 1 ticker. rf = risk-free rate diária (default 0)."""
    end = pd.Timestamp.today().normalize()
    start = (end - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    if prices is None:
        df = fetch_prices(ticker, start=start, end=end, cache_dir=cache_dir)
    else:
        df = prices.copy()

    df = df.dropna(subset=["Close"])
    if len(df) < 60:
        raise ValueError(f"{ticker}: histórico insuficiente ({len(df)} pontos)")

    close = df["Close"].astype(float)
    returns = close.pct_change().dropna()
    n = len(returns)

    # Métricas básicas (anualização: 252 dias úteis)
    total_return = float(close.iloc[-1] / close.iloc[0] - 1)
    years = n / 252.0
    cagr = float((1 + total_return) ** (1 / years) - 1) if years > 0 else 0.0

    vol_daily = float(returns.std())
    vol_annual = vol_daily * np.sqrt(252)

    excess_daily = returns - rf
    sharpe = _safe_div(float(excess_daily.mean()), vol_daily) * np.sqrt(252)

    # Sortino: usa só downside deviation
    downside = returns[returns < 0]
    downside_std = float(downside.std()) if len(downside) > 0 else 0.0
    sortino = _safe_div(float(excess_daily.mean()), downside_std) * np.sqrt(252)

    # Max drawdown
    cum = (1 + returns).cumprod()
    running_max = cum.cummax()
    dd = (cum - running_max) / running_max
    max_dd = float(dd.min())

    calmar = _safe_div(cagr, abs(max_dd))

    # Score composto: Sharpe domina, mas penaliza drawdown grande e vol alta.
    # Pesos escolhidos para favorecer ativos com bom risco-ajustado E recuperação.
    # Saturados para evitar outliers absurdos.
    s_sharpe = max(min(sharpe, 5.0), -5.0)
    s_sortino = max(min(sortino, 5.0), -5.0)
    s_calmar = max(min(calmar, 5.0), -5.0)
    composite = 0.5 * s_sharpe + 0.3 * s_sortino + 0.2 * s_calmar

    return QuantMetrics(
        ticker=ticker,
        as_of=close.index[-1].strftime("%Y-%m-%d"),
        n_obs=n,
        total_return=total_return,
        cagr=cagr,
        sharpe=float(sharpe) if np.isfinite(sharpe) else 0.0,
        sortino=float(sortino) if np.isfinite(sortino) else 0.0,
        calmar=float(calmar) if np.isfinite(calmar) else 0.0,
        max_dd=max_dd,
        volatility=vol_annual,
        composite_score=float(composite),
    )


def scan_universe(
    csv_path: str | Path,
    lookback_days: int = 365,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    max_workers: int = 4,
    fail_silently: bool = True,
) -> pd.DataFrame:
    """
    Lê CSV de tickers (1 coluna: 'ticker') e retorna DataFrame com métricas
    para todos, ordenado por composite_score desc.

    Erros individuais (ticker inexistente, sem dados) são logados e omitidos
    do resultado se fail_silently=True; senão, lança exceção.

    Paraleliza I/O do yfinance com threads (não processos, porque é I/O-bound).
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    csv_path = Path(csv_path)
    universe = pd.read_csv(csv_path)
    if "ticker" not in universe.columns:
        raise ValueError(f"{csv_path}: coluna 'ticker' não encontrada")

    tickers = universe["ticker"].dropna().astype(str).str.strip().tolist()
    tickers = [t for t in tickers if t]  # remove vazios
    logger.info("Escaneando %d tickers de %s", len(tickers), csv_path.name)

    results: list[QuantMetrics] = []
    errors: list[tuple[str, str]] = []

    def _job(t: str):
        try:
            return ("ok", t, compute_metrics(t, lookback_days=lookback_days, cache_dir=cache_dir))
        except Exception as e:
            return ("err", t, str(e))

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = [ex.submit(_job, t) for t in tickers]
            for i, fut in enumerate(as_completed(futures), 1):
                status, ticker, payload = fut.result()
                if status == "ok":
                    results.append(payload)
                else:
                    errors.append((ticker, payload))
                if i % 100 == 0:
                    logger.info("  progresso: %d/%d (%d ok, %d erros)",
                                i, len(tickers), len(results), len(errors))

    if errors and not fail_silently:
        raise RuntimeError(f"Falhas: {errors[:5]}... (total {len(errors)})")

    logger.info("Scan completo: %d ok, %d erros", len(results), len(errors))

    if not results:
        return pd.DataFrame()

    df = pd.DataFrame([r.to_dict() for r in results])
    df = df.sort_values("composite_score", ascending=False).reset_index(drop=True)
    return df
