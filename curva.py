"""
curva.py — Detecção de oportunidades baseada em desvio de curva de tendência.

Núcleo determinístico (sem LLM): dado um ticker, retorna z-score em relação
a uma curva polinomial ajustada em log-preço, com sigma rolling adaptativo.

Sem look-ahead bias (modelo treinado até T, avaliação no ponto T).
Cache parquet incremental para evitar redownload diário.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, asdict
from datetime import date
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# Cache: dentro do diretório do plugin para isolamento, configurável via env
DEFAULT_CACHE_DIR = Path(
    os.environ.get("STOCK_SCANNER_CACHE", "~/.hermes/data/stock-scanner/cache")
).expanduser()


def _cache_path(cache_dir: Path, ticker: str) -> Path:
    safe = ticker.replace("/", "_").replace("\\", "_")
    return cache_dir / f"{safe}.parquet"


def fetch_prices(
    ticker: str,
    start: str | date,
    end: str | date | None = None,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    force_refresh: bool = False,
) -> pd.DataFrame:
    """Baixa OHLCV via yfinance com cache incremental em parquet."""
    import yfinance as yf

    cache_dir.mkdir(parents=True, exist_ok=True)
    path = _cache_path(cache_dir, ticker)
    end_date = pd.Timestamp(end) if end else pd.Timestamp.today().normalize()

    cached = None
    fetch_start = str(start)
    if path.exists() and not force_refresh:
        try:
            cached = pd.read_parquet(path)
            cached.index = pd.to_datetime(cached.index)
            last_cached = cached.index.max()
            if last_cached >= end_date - pd.Timedelta(days=1):
                return cached.loc[pd.Timestamp(start):end_date].copy()
            fetch_start = (last_cached + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        except Exception as e:
            logger.warning("cache corrompido para %s (%s)", ticker, e)
            cached = None
            fetch_start = str(start)

    try:
        new = yf.download(
            ticker,
            start=fetch_start,
            end=(end_date + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
            progress=False,
            auto_adjust=True,
            threads=False,
        )
    except Exception as e:
        if cached is not None:
            logger.warning("yfinance falhou (%s), usando cache para %s", e, ticker)
            return cached.loc[pd.Timestamp(start):end_date].copy()
        raise

    if new.empty and cached is None:
        raise ValueError(f"Sem dados para {ticker} em [{start}, {end_date.date()}]")

    if isinstance(new.columns, pd.MultiIndex):
        new.columns = new.columns.get_level_values(0)

    if cached is not None and not new.empty:
        combined = pd.concat([cached, new[~new.index.isin(cached.index)]])
        combined = combined.sort_index()
    else:
        combined = new if cached is None else cached

    combined = combined.ffill().dropna(how="all")
    try:
        combined.to_parquet(path)
    except Exception as e:
        logger.warning("falha ao salvar cache de %s: %s", ticker, e)
    return combined.loc[pd.Timestamp(start):end_date].copy()


@dataclass
class CurveResult:
    ticker: str
    as_of: str
    last_price: float
    fitted: float
    residual: float
    rolling_std: float
    z_score: float
    upper_band: float
    lower_band: float
    signal: str
    signal_strength: float
    n_obs: int
    sigma_threshold: float
    poly_degree: int
    rolling_window: int

    def to_dict(self) -> dict:
        return asdict(self)


def _fit_trend(dates_ordinal: np.ndarray, log_prices: np.ndarray, degree: int):
    x = dates_ordinal.astype(float)
    x_mean, x_std = x.mean(), x.std()
    if x_std == 0:
        x_std = 1.0
    x_norm = (x - x_mean) / x_std
    coeffs = np.polyfit(x_norm, log_prices, deg=degree)
    return np.polyval(coeffs, x_norm), (coeffs, x_mean, x_std)


def analyze_ticker(
    ticker: str,
    lookback_days: int = 1200,
    poly_degree: int = 2,
    rolling_window: int = 60,
    sigma_threshold: float = 2.0,
    strong_sigma: float = 2.5,
    end_date: str | date | None = None,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    prices: Optional[pd.DataFrame] = None,
) -> CurveResult:
    """Analisa um ticker e retorna sinal para o último dia disponível."""
    end = pd.Timestamp(end_date) if end_date else pd.Timestamp.today().normalize()
    start = (end - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    if prices is None:
        df = fetch_prices(ticker, start=start, end=end, cache_dir=cache_dir)
    else:
        df = prices.copy()

    df = df.dropna(subset=["Close"])
    if len(df) < max(rolling_window * 2, 50):
        raise ValueError(f"{ticker}: histórico insuficiente ({len(df)} pontos)")

    df = df.reset_index()
    date_col = "Date" if "Date" in df.columns else df.columns[0]
    df["_ord"] = pd.to_numeric(df[date_col].map(pd.Timestamp.toordinal))

    log_price = np.log(df["Close"].to_numpy())
    fitted_log, _ = _fit_trend(df["_ord"].to_numpy(), log_price, poly_degree)
    fitted = np.exp(fitted_log)

    residuals = log_price - fitted_log
    rolling_std = (
        pd.Series(residuals).rolling(rolling_window, min_periods=rolling_window // 2).std()
    )

    last_idx = len(df) - 1
    last_price = float(df["Close"].iloc[last_idx])
    last_fitted = float(fitted[last_idx])
    last_resid = float(residuals[last_idx])
    last_std = float(rolling_std.iloc[last_idx]) if not np.isnan(rolling_std.iloc[last_idx]) else float(np.std(residuals))

    z = last_resid / last_std if last_std > 0 else 0.0
    upper = float(np.exp(fitted_log[last_idx] + sigma_threshold * last_std))
    lower = float(np.exp(fitted_log[last_idx] - sigma_threshold * last_std))

    if z <= -strong_sigma:
        signal = "strong_buy"
    elif z <= -sigma_threshold:
        signal = "buy"
    elif z >= strong_sigma:
        signal = "strong_sell"
    elif z >= sigma_threshold:
        signal = "sell"
    else:
        signal = "neutral"

    strength = float(min(abs(z) / 4.0, 1.0))
    as_of = pd.Timestamp(df[date_col].iloc[last_idx]).strftime("%Y-%m-%d")

    return CurveResult(
        ticker=ticker,
        as_of=as_of,
        last_price=last_price,
        fitted=last_fitted,
        residual=last_resid,
        rolling_std=last_std,
        z_score=z,
        upper_band=upper,
        lower_band=lower,
        signal=signal,
        signal_strength=strength,
        n_obs=len(df),
        sigma_threshold=sigma_threshold,
        poly_degree=poly_degree,
        rolling_window=rolling_window,
    )
