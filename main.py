"""BTC Race 24h bot: EMA(60) dip-buy, long only, deterministic, stdlib only.

The bot buys all-in when the close is at least 120 bps below the EMA(60)
of closes. Exits are measured from the fill price: take profit +200 bps,
stop -150 bps, trailing stop -200 bps from the highest close since entry.
It flattens at bar 1400. If no trade has filled by bar 1200, it takes a
best-effort all-in entry any time up to bar 1380 so the >=1-trade
guardrail can never zero the entry. There is no momentum leg: on choppy
windows it whipsaws and gives the edge back. All arithmetic is integer;
the bot never reads the clock, the environment or unseeded randomness.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
BPS = 10_000

EMA_LEN = 60
DIP_BPS = 120
TAKE_BPS = 200
STOP_BPS = 150
TRAIL_BPS = 200
FLATTEN_SEQ = 1400
FORCED_FROM = 1200
FORCED_TO = 1380
MAX_SLIP_BPS = 300


def sell_all(state):
    """Sell the whole position (one order empties it)."""
    holding = state.positions[SYMBOL]
    return {"side": "sell", "symbol": SYMBOL, "qty": holding.qty,
            "max_slippage_bps": MAX_SLIP_BPS}


def buy_all(state):
    """Spend all cash on one buy."""
    return {"side": "buy", "symbol": SYMBOL,
            "notional_quote_units": state.cash, "max_slippage_bps": MAX_SLIP_BPS}


class Bot:
    """Per-run state: the EMA, the entry price and peak, and the trade count."""

    def __init__(self):
        self.ema = None
        self.bars = 0
        self.last_t = None
        self.entry_price = None
        self.peak = None
        self.trades = 0

    def on_batch(self, state, batch):
        # Fold the fills of the orders decided on the previous batch: learn
        # the entry price and count filled orders.
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            self.trades += 1
            if fill.get("side") == "buy":
                self.entry_price = int(fill["price"])
                self.peak = self.entry_price
            else:
                self.entry_price = None
                self.peak = None

        # Update the EMA on a new bar only; a batch with no bar for the
        # symbol leaves the EMA alone.
        bar = state.latest.get(SYMBOL)
        if bar is not None and bar["t"] != self.last_t:
            self.last_t = bar["t"]
            close = int(bar["c"])
            if self.ema is None:
                self.ema = close
            else:
                self.ema = (2 * close + (EMA_LEN - 1) * self.ema) // (EMA_LEN + 1)
            self.bars += 1
            if self.entry_price is not None and close > self.peak:
                self.peak = close

        if state.warming_up:
            return []

        seq = state.seq
        holding = state.positions.get(SYMBOL)
        if holding is not None:
            # If a fill was missed, fall back to the cost-implied price.
            if self.entry_price is None and holding.qty > 0:
                sym = state.symbols[SYMBOL]
                scale = 10 ** (sym["qty_scale"] + sym["price_scale"])
                quote = 10 ** state.hello["capital"]["quote_scale"]
                self.entry_price = holding.cost * scale // (holding.qty * quote)
                self.peak = self.entry_price
            close = state.close(SYMBOL)
            if close is None or self.entry_price is None:
                return []
            if seq >= FLATTEN_SEQ:
                return [sell_all(state)]
            if close * BPS >= self.entry_price * (BPS + TAKE_BPS):
                return [sell_all(state)]
            if close * BPS <= self.entry_price * (BPS - STOP_BPS):
                return [sell_all(state)]
            if self.peak is not None and close * BPS <= self.peak * (BPS - TRAIL_BPS):
                return [sell_all(state)]
            return []

        # Flat: no new buys once the flatten bar is reached.
        if seq >= FLATTEN_SEQ:
            return []
        close = state.close(SYMBOL)
        if close is None or self.ema is None or self.bars < EMA_LEN:
            return []
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        if state.cash < min_notional:
            return []
        if self.trades == 0 and FORCED_FROM <= seq <= FORCED_TO:
            return [buy_all(state)]
        if close * BPS <= self.ema * (BPS - DIP_BPS):
            return [buy_all(state)]
        return []


def main():
    makefun_bars.run(Bot().on_batch)


if __name__ == "__main__":
    main()
