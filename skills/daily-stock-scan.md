---
name: daily-stock-scan
description: |
  Scan diário de oportunidades em mercados acionários. Executa pipeline
  completo (quantstats + curva) sobre cada universo configurado, ranqueia,
  e apresenta as top picks via Telegram.
trigger:
  - "/scan"
  - "rode o scan diário"
  - "analise o mercado hoje"
tools_required:
  - pipeline_run
  - quant_scan
  - curve_scan
---

# Daily Stock Scan

## Objetivo

Identificar oportunidades de compra/venda do dia em cada universo configurado,
combinando métricas de risco-retorno (quantstats) com timing de entrada (desvio
da curva de tendência).

## Universos configurados

- `etf_br` — ETFs negociados na B3 (~100 ativos)
- `stocks_us` — Ações listadas nas bolsas dos EUA (~3500 ativos)

(Outros universos podem ser adicionados em `~/.hermes/plugins/stock-scanner/universes/`)

## Procedimento

Para cada universo, faça **uma chamada** à tool `pipeline_run`:

```
pipeline_run(universe="etf_br", quant_top_n=50, final_n=5)
pipeline_run(universe="stocks_us", quant_top_n=100, final_n=10)
```

Use `final_n=5` para universos pequenos (<200 ativos) e `final_n=10` para grandes.
O `quant_top_n` controla quantos sobreviventes do estágio 1 passam para o estágio 2.

## Como interpretar e apresentar resultados

A tool retorna um JSON com `picks` ordenadas por `final_score`. Cada pick tem:

- **signal**: `strong_buy` / `buy` / `neutral` / `sell` / `strong_sell`
- **z_score**: desvio em sigmas da curva de tendência. z < -2 = potencial compra,
  z > +2 = potencial venda. Quanto mais extremo, mais forte o sinal.
- **sharpe**: índice de Sharpe anualizado do ativo no período.
- **composite_score**: score quant combinado (Sharpe + Sortino + Calmar).
- **final_score**: combinação ponderada de qualidade quant (60%) + força do
  sinal de timing (40%).

### Filtros antes de apresentar

1. **Descarte sinais `neutral`** a menos que o usuário peça explicitamente para
   ver todos. Sinais neutros não são oportunidades de timing.
2. **Priorize sinais `buy`/`strong_buy`** sobre `sell`/`strong_sell` por
   default (estratégia long-only é o caso de uso mais comum). Se o usuário
   tiver preferência diferente, ela está na memória.
3. **Mencione conflitos**: se um ativo tem Sharpe altíssimo mas z extremamente
   negativo, isso pode indicar quebra recente da tendência — comente.

### Formato da mensagem

Para cada universo, gere uma mensagem curta e legível em Telegram (Markdown V1):

```
📊 *ETF BR — 2026-05-17*
Total escaneado: 100 ativos

🟢 *BOVA11.SA* @ R$ 145.20
   z=-2.1σ | Sharpe=1.8 | sinal=buy
   ↳ Oportunidade: caiu da banda inferior, qualidade quant boa.

🟢🟢 *IVVB11.SA* @ R$ 320.50
   z=-2.6σ | Sharpe=2.1 | sinal=strong_buy
   ↳ Forte oportunidade de compra.

⚠ Sem sinais para os demais ativos do top 5.
```

### Quando algo dá errado

- Se `pipeline_run` retornar `picks: []`, informe ao usuário que o universo foi
  escaneado mas nenhum ativo cruzou as bandas hoje (mercado em regime calmo).
- Se houver erros de download (yfinance fora do ar, ticker delistado), reporte
  o número de falhas sem listar todos os tickers — o cache cobre execuções
  posteriores.
- **Nunca invente preços ou sinais.** Se a tool falhou, diga que falhou.

## Memória

Ao final do scan, registre na memória durável (`MEMORY.md`):

- Data do scan
- Top 3 picks de cada universo (ticker + sinal)
- Quaisquer eventos anômalos (muitas falhas, mercado em queda generalizada)

Isso permite acompanhar a evolução das recomendações ao longo do tempo e
detectar padrões (ex: um mesmo ativo virando candidato várias vezes na semana).

## Limites e responsabilidade

Este scan é uma **ferramenta analítica**, não recomendação de investimento. As
métricas e sinais são puramente estatísticos e não consideram:
- Eventos corporativos (earnings, fusões, dividendos especiais)
- Notícias macro ou setoriais
- Liquidez do ativo no dia
- Perfil de risco do usuário

Sempre inclua um lembrete sutil ao final da mensagem do tipo:
*"Sinais quantitativos. Verifique notícias e liquidez antes de operar."*
