"""
stock-scanner — Hermes Agent plugin

Expõe tools determinísticos para o agente:
  - quant_scan: ranqueia universo por métricas de risco
  - curve_scan: avalia desvio de tendência para tickers específicos
  - pipeline_run: roda pipeline completo (quant → curve → picks finais)

E um slash command /scan que dispara o pipeline interativamente.

A lógica de negócio fica nos módulos curva.py, quant.py, pipeline.py.
Aqui só fazemos o wiring com Hermes.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

# Garante que módulos irmãos sejam importáveis quando Hermes carrega o plugin
_PLUGIN_DIR = Path(__file__).parent
if str(_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_DIR))

logger = logging.getLogger("stock-scanner")

# Diretório onde ficam os CSVs de universo (stocks_us.csv, etf_br.csv, ...)
UNIVERSES_DIR = _PLUGIN_DIR / "universes"


def _list_universes() -> list[str]:
    if not UNIVERSES_DIR.exists():
        return []
    return sorted(p.name for p in UNIVERSES_DIR.glob("*.csv"))


def _resolve_universe(name: str) -> Path:
    """Aceita 'etf_br', 'etf_br.csv', ou caminho absoluto. Retorna Path validado."""
    p = Path(name)
    if p.is_absolute() and p.exists():
        return p
    candidate = UNIVERSES_DIR / name
    if not name.endswith(".csv"):
        candidate = UNIVERSES_DIR / f"{name}.csv"
    if not candidate.exists():
        available = ", ".join(_list_universes()) or "(nenhum)"
        raise FileNotFoundError(
            f"Universo '{name}' não encontrado em {UNIVERSES_DIR}. "
            f"Disponíveis: {available}"
        )
    return candidate


# ──────────────────────────────────────────────────────────────────
# Tool handlers
# ──────────────────────────────────────────────────────────────────

def _handle_quant_scan(params: dict) -> str:
    """Tool: scan quantstats sobre um universo, retorna ranking JSON."""
    from quant import scan_universe

    universe = params.get("universe", "etf_br")
    top_n = int(params.get("top_n", 20))
    lookback_days = int(params.get("lookback_days", 365))

    csv_path = _resolve_universe(universe)
    df = scan_universe(csv_path, lookback_days=lookback_days)

    if df.empty:
        return json.dumps({"error": "no_data", "universe": str(csv_path)})

    top = df.head(top_n)
    return json.dumps({
        "universe": csv_path.name,
        "total_scanned": len(df),
        "top_n": len(top),
        "as_of": top["as_of"].iloc[0] if len(top) > 0 else None,
        "results": top[[
            "ticker", "composite_score", "sharpe", "sortino", "calmar",
            "max_dd", "cagr", "volatility"
        ]].round(4).to_dict(orient="records"),
    }, ensure_ascii=False, indent=2)


def _handle_curve_scan(params: dict) -> str:
    """Tool: analisa desvio de curva para 1+ tickers específicos."""
    from curva import analyze_ticker

    tickers_raw = params.get("tickers", "")
    if isinstance(tickers_raw, str):
        tickers = [t.strip() for t in tickers_raw.split(",") if t.strip()]
    else:
        tickers = [str(t).strip() for t in tickers_raw if str(t).strip()]

    if not tickers:
        return json.dumps({"error": "no_tickers_provided"})

    lookback = int(params.get("lookback_days", 1200))
    sigma = float(params.get("sigma_threshold", 2.0))

    results, errors = [], []
    for t in tickers:
        try:
            r = analyze_ticker(t, lookback_days=lookback, sigma_threshold=sigma)
            results.append(r.to_dict())
        except Exception as e:
            errors.append({"ticker": t, "error": str(e)})

    return json.dumps({
        "results": results,
        "errors": errors,
    }, ensure_ascii=False, indent=2)


def _handle_pipeline_run(params: dict) -> str:
    """Tool: roda pipeline completo, retorna summary + picks."""
    from pipeline import run_pipeline

    universe = params.get("universe", "etf_br")
    quant_top_n = int(params.get("quant_top_n", 50))
    final_n = int(params.get("final_n", 10))

    csv_path = _resolve_universe(universe)
    result = run_pipeline(
        csv_path,
        quant_top_n=quant_top_n,
        final_n=final_n,
    )

    picks_df = result["picks"]
    payload = {
        "universe": result["universe"],
        "total_scanned": len(result["quant_results"]),
        "summary": result["summary"],
        "picks": picks_df[[
            "ticker", "last_price", "signal", "z_score",
            "sharpe", "composite_score", "final_score",
        ]].round(4).to_dict(orient="records") if not picks_df.empty else [],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


# ──────────────────────────────────────────────────────────────────
# Slash command — atalho interativo
# ──────────────────────────────────────────────────────────────────

def _slash_scan(ctx, args: str) -> str:
    """`/scan [universe]` — dispara pipeline e injeta resultado no chat."""
    universe = args.strip() or "etf_br"
    try:
        result = _handle_pipeline_run({"universe": universe, "final_n": 10})
        return f"✅ Scan completo de `{universe}`:\n\n{result}"
    except Exception as e:
        return f"❌ Falhou: {e}"


# ──────────────────────────────────────────────────────────────────
# Schemas (o que o LLM vê)
# ──────────────────────────────────────────────────────────────────

_SCHEMA_QUANT = {
    "name": "quant_scan",
    "description": (
        "Ranqueia um universo de tickers por métricas de risco-retorno "
        "(Sharpe, Sortino, Calmar, Max DD). Usa cache local de preços. "
        "Retorna os top N melhores ativos do universo."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "universe": {
                "type": "string",
                "description": (
                    "Nome do CSV de universo (ex: 'etf_br', 'stocks_us'). "
                    "Lista disponíveis com /scan."
                ),
            },
            "top_n": {
                "type": "integer",
                "description": "Quantos melhores retornar (default: 20)",
                "default": 20,
            },
            "lookback_days": {
                "type": "integer",
                "description": "Janela em dias de calendário (default: 365)",
                "default": 365,
            },
        },
        "required": ["universe"],
    },
}

_SCHEMA_CURVE = {
    "name": "curve_scan",
    "description": (
        "Analisa desvio de tendência para tickers específicos. "
        "Calcula z-score em relação a curva polinomial ajustada em log-preço, "
        "com bandas de volatilidade adaptativas. "
        "Identifica oportunidades de timing (buy/sell quando |z| > threshold)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "tickers": {
                "type": "string",
                "description": (
                    "Tickers separados por vírgula, ex: 'AAPL,MSFT,PETR4.SA'"
                ),
            },
            "lookback_days": {
                "type": "integer",
                "description": "Janela de treino em dias (default: 1200 ~ 4.5 anos)",
                "default": 1200,
            },
            "sigma_threshold": {
                "type": "number",
                "description": "Limiar de desvio para sinal buy/sell (default: 2.0)",
                "default": 2.0,
            },
        },
        "required": ["tickers"],
    },
}

_SCHEMA_PIPELINE = {
    "name": "pipeline_run",
    "description": (
        "Roda pipeline completo para um universo: "
        "(1) ranqueia por quantstats, (2) avalia top-N pela curva, "
        "(3) seleciona N picks finais por score combinado. "
        "Use esta tool para o scan diário."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "universe": {
                "type": "string",
                "description": "Nome do CSV de universo (ex: 'etf_br', 'stocks_us')",
            },
            "quant_top_n": {
                "type": "integer",
                "description": "Quantos top do quant scan passam para o curve scan (default: 50)",
                "default": 50,
            },
            "final_n": {
                "type": "integer",
                "description": "Quantos picks finais retornar (default: 10)",
                "default": 10,
            },
        },
        "required": ["universe"],
    },
}


# ──────────────────────────────────────────────────────────────────
# Entry point Hermes
# ──────────────────────────────────────────────────────────────────

def register(ctx):
    """Chamado pelo Hermes na inicialização do plugin."""
    ctx.register_tool("quant_scan", _SCHEMA_QUANT, _handle_quant_scan)
    ctx.register_tool("curve_scan", _SCHEMA_CURVE, _handle_curve_scan)
    ctx.register_tool("pipeline_run", _SCHEMA_PIPELINE, _handle_pipeline_run)

    # Slash command para uso interativo
    ctx.register_command(
        "scan",
        _slash_scan,
        description="Roda pipeline diário. Uso: /scan [universe]",
    )

    available = _list_universes()
    logger.info(
        "stock-scanner v0.1.0 carregado. Universos disponíveis: %s",
        available or "(nenhum — adicione CSVs em universes/)",
    )
