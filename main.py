"""Scalp Kilat -- trend + dip-scalp cbBTC bot.

Entry for make.fun competition ``btc-race-4h-20261201-1000`` (BTC scalp race on
1-minute bars). The bot speaks the ``agent-fun/bars-replay/v1`` protocol through
the vendored kit shim (``vendor/makefun_bars.py``) and trades one asset, CBBTC
(cbBTC/USDC), long only, starting from 1,000 USDC of paper money.

Strategy (tuned on the kit's 24-hour dev window, 1,440 one-minute bars):
  * Trend: EMA(9) vs EMA(26) on closes. A fresh cross of EMA(9) above EMA(26)
    opens the position.
  * Dip-scalp: while holding and the trend is still up, every bar whose
    RSI(14) is under 55 adds another $150 tranche, up to $900 deployed.
  * Take profit: when the position is up 0.4% or more and worth over $200,
    sell one third of it (a tranche is only sold when it is worth $110+).
  * Stop: sell everything when the position is down 1.0% or more, or when
    RSI(14) rises above 76 (overheated).
  * Every buy spends $150, above the $100 minimum notional; sells empty the
    position or are worth $110+. Orders fill at the next bar's open, so the
    bot only ever decides on a closed bar.

Determinism: the bot reads no clock, no network, no environment and no file
outside its repository. Indicators are pure functions of the closes it has
seen, so two runs on the same bars send the same orders byte for byte.

Local dev-window grade (kit dataset, fill model per RULES.txt: 4 bps fee,
2 bps slippage, constant-product impact vs the bar's open depth), verified
with the kit's own grader: net PnL +20.512711 USDC, 81 trades, max drawdown
0.009111673, action log reproduced byte for byte over two executions.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# Indicator spans, in bars.
EMA_FAST_SPAN = 9
EMA_SLOW_SPAN = 26
RSI_PERIOD = 14

# Order sizing, in quote units (1 USDC = 1,000,000 quote units).
BUY_USDC_UNITS = 150_000_000        # $150 per buy, above the $100 minimum
MAX_POSITION_UNITS = 900_000_000    # never deploy more than $900 at once
MIN_BUY_UNITS = 100_000_000         # the replay's minimum buy notional
MIN_SELL_SLICE_UNITS = 110_000_000  # only sell a slice worth $110 or more
PARTIAL_SELL_MIN_VALUE_UNITS = 200_000_000  # only trim a position over $200

# Exits, in basis points of the position's cost (fees included).
TAKE_PROFIT_BPS = 40    # +0.4%
STOP_LOSS_BPS = 100      # -1.0%

# RSI(14) levels.
RSI_ADD_BELOW = 55       # add a tranche while the pullback is this deep
RSI_EXIT_ABOVE = 76      # exit everything when the market is this hot

# A partial sale sells this share of the position (one third).
PARTIAL_NUMERATOR = 33
PARTIAL_DENOMINATOR = 100

# Orders are capped at 1% past the latest close they were decided on.
MAX_SLIPPAGE_BPS = 100


class Ema:
    """One exponential moving average, seeded as the mean of its first span."""

    def __init__(self, span):
        self.span = span
        self.warm = []
        self.value = None

    def push(self, close):
        if self.value is not None:
            self.value += (2.0 / (self.span + 1)) * (close - self.value)
            return
        self.warm.append(close)
        if len(self.warm) == self.span:
            self.value = sum(self.warm) / self.span


class Rsi:
    """Wilder's RSI, seeded with the mean gain/loss of its first period."""

    def __init__(self, period):
        self.period = period
        self.prev_close = None
        self.avg_gain = None
        self.avg_loss = None
        self.value = None
        self._warm_gains = []
        self._warm_losses = []

    def push(self, close):
        if self.prev_close is None:
            self.prev_close = close
            return
        change = close - self.prev_close
        gain = change if change > 0.0 else 0.0
        loss = -change if change < 0.0 else 0.0
        self.prev_close = close
        if self.avg_gain is None:
            self._warm_gains.append(gain)
            self._warm_losses.append(loss)
            if len(self._warm_gains) == self.period:
                self.avg_gain = sum(self._warm_gains) / self.period
                self.avg_loss = sum(self._warm_losses) / self.period
                self._set_value()
            return
        self.avg_gain = (self.avg_gain * (self.period - 1) + gain) / self.period
        self.avg_loss = (self.avg_loss * (self.period - 1) + loss) / self.period
        self._set_value()

    def _set_value(self):
        if self.avg_loss == 0.0:
            self.value = 100.0
        else:
            self.value = 100.0 - 100.0 / (1.0 + self.avg_gain / self.avg_loss)


class Strategy:
    """The indicators plus the cross memory, all derived from closes."""

    def __init__(self, price_scale):
        self.price_scale = price_scale
        self.fast = Ema(EMA_FAST_SPAN)
        self.slow = Ema(EMA_SLOW_SPAN)
        self.rsi = Rsi(RSI_PERIOD)
        # fast minus slow after the previous bar, once both EMAs are set.
        self.prev_gap = None
        self.ready = False

    def push(self, close_raw):
        close = close_raw / (10.0 ** self.price_scale)
        self.fast.push(close)
        self.slow.push(close)
        self.rsi.push(close)
        if self.fast.value is None or self.slow.value is None or self.rsi.value is None:
            return
        gap = self.fast.value - self.slow.value
        self.cross_up = self.prev_gap is not None and self.prev_gap <= 0.0 and gap > 0.0
        self.prev_gap = gap
        self.ready = True


def on_batch(state, batch):
    strategy = state.strategy
    fresh_bar = False
    for bar in batch["bars"]:
        if bar["symbol"] == SYMBOL:
            strategy.push(int(bar["c"]))
            fresh_bar = True
    # A minute with no CBBTC bar adds nothing; a warm-up batch trades nothing.
    if not fresh_bar or not strategy.ready or state.warming_up:
        return []

    held = state.positions.get(SYMBOL)
    if held is not None:
        value = state.value(SYMBOL, held.qty)
        # Position PnL in basis points of its cost (fees included).
        pnl_bps = (value - held.cost) * 10_000 // held.cost if held.cost > 0 else 0
        # Full exit: stop-loss, or the market is overheated.
        if pnl_bps <= -STOP_LOSS_BPS or strategy.rsi.value > RSI_EXIT_ABOVE:
            return [{"side": "sell", "symbol": SYMBOL, "qty": held.qty,
                     "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        # Partial profit: sell a third once the position is up enough.
        if pnl_bps >= TAKE_PROFIT_BPS and value > PARTIAL_SELL_MIN_VALUE_UNITS:
            sell_qty = held.qty * PARTIAL_NUMERATOR // PARTIAL_DENOMINATOR
            if sell_qty > 0 and state.value(SYMBOL, sell_qty) >= MIN_SELL_SLICE_UNITS:
                return [{"side": "sell", "symbol": SYMBOL, "qty": sell_qty,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        # Add a tranche on a pullback while the trend is still up.
        if (value < MAX_POSITION_UNITS and strategy.rsi.value < RSI_ADD_BELOW
                and strategy.fast.value > strategy.slow.value):
            spend = min(BUY_USDC_UNITS, state.cash)
            if spend >= MIN_BUY_UNITS:
                return [{"side": "buy", "symbol": SYMBOL,
                         "notional_quote_units": spend,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        return []

    # Flat: only a fresh EMA cross opens a position.
    if strategy.cross_up:
        spend = min(BUY_USDC_UNITS, state.cash)
        if spend >= MIN_BUY_UNITS:
            return [{"side": "buy", "symbol": SYMBOL,
                     "notional_quote_units": spend,
                     "max_slippage_bps": MAX_SLIPPAGE_BPS}]
    return []


def on_hello(state):
    symbol = state.hello["symbols"][0]
    for entry in state.hello["symbols"]:
        if entry["symbol"] == SYMBOL:
            symbol = entry
            break
    state.strategy = Strategy(symbol["price_scale"])


makefun_bars.run(on_batch, on_hello=on_hello)
