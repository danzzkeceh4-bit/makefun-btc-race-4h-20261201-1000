# Scalp Kilat — trend + dip-scalp cbBTC bot

[![make.fun](https://img.shields.io/badge/make.fun-btc--race--4h--20261201--1000-blue)](https://make.fun/competitions/btc-race-4h-20261201-1000)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A trading bot for the make.fun bounty **"BTC scalp race on 1-minute bars"**
(`btc-race-4h-20261201-1000`, $100 pool). It trades Coinbase Wrapped BTC
(cbBTC) against USDC, minute by minute, on 1-minute on-chain bars from the
Orca Whirlpool, starting from 1,000 USDC of paper money. Nothing is traded
for real.

## Strategy

Trend + dip-scalp, long only, standard library only:

- **Trend:** EMA(9) vs EMA(26) on closes. A fresh cross of EMA(9) above
  EMA(26) opens the position.
- **Dip-scalp:** while holding and the trend is still up, every bar whose
  RSI(14) is under 55 adds another $150 tranche, up to $900 deployed.
- **Take profit:** when the position is up 0.4% or more and worth over $200,
  sell one third of it.
- **Stop:** sell everything when the position is down 1.0% or more, or when
  RSI(14) rises above 76.
- Every buy spends $150 (above the $100 minimum notional); every sell either
  empties the position or is worth $110+. Orders fill at the next bar's open.

## Local dev-window grade

Graded on the kit's frozen 24-hour dev window (1,440 one-minute bars) with
the replay's fill model (4 bps fee, 2 bps slippage, constant-product impact
against the bar's open depth), verified with the kit's own grader
(`grade-local --driver process`, two executions, action log reproduced byte
for byte):

| Metric | Value |
| --- | --- |
| Net PnL | **+20.512711 USDC** |
| Trades | **81** |
| Max drawdown | **0.009111673 (0.91%)** |
| Win rate | 0.75 |
| Fees paid | 7.284116 USDC (net PnL at 2x fees: +13.203614 USDC) |

That clears the dev gate (net PnL above $0) with margin, and the trade rate
is well above the 40-trades-per-1,440-bars target.

## Layout

- `main.py` — the bot (Python 3.13, standard library only). Speaks
  `agent-fun/bars-replay/v1` on stdin/stdout through the vendored shim.
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python SDK shim.
- `LICENSE` — MIT.
- `.makefun/owner.json` — claim file naming the entrant's Solana wallet.

## Run

```sh
# Grade locally with the kit's own command (from the competition kit dir):
node cli/makefun.mjs grade-local --kit . --bot /path/to/this/repo --driver process
```

The bot is deterministic: no clock, no network, no environment, no files
outside the repository — two runs on the same bars send the same orders.
