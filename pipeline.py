"""
pipeline.py — Orquestra os 3 estágios do scan diário.

  1. quant.scan_universe(csv) → ranking por Sharpe/Sortino/Calmar
  2. para top_n: curva.analyze_ticker → z-score vs curva
  3. seleção final: combina rank quant + |z-score| favorecendo
     ativos sólidos QUE ALÉM DISSO estão fora da banda (oportunidade
     de timing).

O resultado é um DataFrame ranqueado pronto para apresentar.
"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd

from curva import analyze_ticker, DEFAULT_CACHE_DIR
from quant import scan_universe

logger = logging.getLogger(__name__)


def run_pipeline(
    universe_csv: str | Path,
    quant_top_n: int = 50,
    final_n: int = 10,
    lookback_quant: int = 365,
    lookback_curve: int = 1200,
    sigma_threshold: float = 2.0,
    cache_dir: Path = DEFAULT_CACHE_DIR,
) -> dict:
    """
    Executa o pipeline para um CSV de universo.

    Retorna dict com:
      - universe: nome do arquivo
      - quant_results: DataFrame completo de métricas
      - curve_results: DataFrame só dos top_quant_n com z-score
      - picks: final_n recomendações finais (ranqueadas)
      - summary: texto curto pronto para Telegram
    """
    universe_csv = Path(universe_csv)
    logger.info("== Pipeline iniciado para %s ==", universe_csv.name)

    # --- Estágio 1: quantstats sobre o universo inteiro ---
    quant_df = scan_universe(
        universe_csv,
        lookback_days=lookback_quant,
        cache_dir=cache_dir,
    )

    if quant_df.empty:
        return {
            "universe": universe_csv.name,
            "quant_results": quant_df,
            "curve_results": pd.DataFrame(),
            "picks": pd.DataFrame(),
            "summary": f"❌ {universe_csv.name}: nenhum dado válido obtido.",
        }

    top_quant = quant_df.head(quant_top_n).copy()
    top_quant["quant_rank"] = range(1, len(top_quant) + 1)

    # --- Estágio 2: curva sobre top-N do estágio 1 ---
    curve_rows = []
    for _, row in top_quant.iterrows():
        try:
            res = analyze_ticker(
                row["ticker"],
                lookback_days=lookback_curve,
                sigma_threshold=sigma_threshold,
                cache_dir=cache_dir,
            )
            curve_rows.append(res.to_dict())
        except Exception as e:
            logger.warning("curve_scan falhou para %s: %s", row["ticker"], e)

    curve_df = pd.DataFrame(curve_rows)

    if curve_df.empty:
        return {
            "universe": universe_csv.name,
            "quant_results": quant_df,
            "curve_results": curve_df,
            "picks": pd.DataFrame(),
            "summary": f"⚠ {universe_csv.name}: ranking quant OK, mas curve scan falhou em todos.",
        }

    # --- Estágio 3: combina ranks ---
    merged = top_quant.merge(curve_df, on="ticker", suffixes=("", "_curve"))

    # Score final: queremos ativos com bom score quant que TAMBÉM estejam
    # fora da banda (oportunidade de entrada/saída).
    # |z| alto = sinal forte; sinal negativo (buy) é preferido (compra na queda)
    # mas estratégia long-only/short pode ser decidida pelo usuário.
    merged["abs_z"] = merged["z_score"].abs()
    merged["final_score"] = (
        # quant score normalizado para [0, 1] dentro do top_n
        (merged["composite_score"] - merged["composite_score"].min())
        / (merged["composite_score"].max() - merged["composite_score"].min() + 1e-9)
    ) * 0.6 + (
        # força do sinal de timing, já em [0, 1]
        merged["signal_strength"]
    ) * 0.4

    picks = merged.sort_values("final_score", ascending=False).head(final_n)

    # --- Resumo textual ---
    lines = [f"📊 *{universe_csv.stem}* — top {final_n} de {len(quant_df)} ativos:\n"]
    for _, p in picks.iterrows():
        emoji = {
            "strong_buy": "🟢🟢", "buy": "🟢",
            "neutral": "⚪", "sell": "🔴", "strong_sell": "🔴🔴",
        }.get(p["signal"], "⚪")
        lines.append(
            f"{emoji} *{p['ticker']}* @ ${p['last_price']:.2f} "
            f"| z={p['z_score']:+.2f} "
            f"| Sharpe={p['sharpe']:.2f} "
            f"| sinal={p['signal']}"
        )
    summary = "\n".join(lines)

    logger.info("Pipeline completo: %d quant, %d curve, %d picks",
                len(quant_df), len(curve_df), len(picks))

    return {
        "universe": universe_csv.name,
        "quant_results": quant_df,
        "curve_results": curve_df,
        "picks": picks,
        "summary": summary,
    }
