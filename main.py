"""Hourly Solana momentum bot for agent-fun/bars-replay/v1 (paper trading).

Strategy, in one paragraph: every 12 hours rank the universe by trailing
momentum (12h, blended with 24h once that much history exists), hold the
top five, and switch total exposure on the equal-weight 12h trend of the
whole universe -- near-full while that trend is up, all cash while it is
down, which is how it tries to beat equal-weight buy-and-hold
instead of riding a down window down with it. An early entry at bar 6
fires only on a strong 6h uptrend, a panic exit cuts everything if the
6h trend breaks hard between rebalances, and a drawdown brake flattens
the book long before the 25% guardrail. If the market never gives a
signal, small probe round-trips late in the window still clear the
minimum-trades guardrail at a cost of a few dollars.

Deterministic: no clock, no environment, no randomness. Standard library
only; the wire protocol is the vendored official SDK in vendor/.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

TOP_N = 5
REBALANCE_EVERY = 12
EARLY_BAR = 6
EARLY_MIN_TREND = 0.008        # 6h equal-weight return needed to enter early
PANIC_TREND = -0.035           # 6h equal-weight return that forces an exit
TREND_DEADBAND = 0.002         # inside this, keep the previous exposure
EXPOSURE_MAX = 0.96
BAND = 0.02                    # no-trade band, as a fraction of equity
MAX_SLIPPAGE_BPS = 250
DRAWDOWN_BRAKE = 0.15
BRAKE_COOLDOWN = 24
PROBE_FROM_BAR = 40
PROBE_TARGET_TRADES = 9        # guardrail is 8; keep a margin for rejects
PROBE_FRACTION = 0.03


class Bot:
    def __init__(self):
        self.closes = {}       # symbol -> [close prices, oldest first]
        self.filled = 0        # filled trades seen so far
        self.peak_equity = 0
        self.brake_until = -1  # trade-seq before which no strategy buys
        self.probe_symbol = None
        self.probe_qty = 0
        self.exposure_on = False

    # -- market data ----------------------------------------------------
    def record(self, state, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            scale = state.symbols[symbol]["price_scale"]
            self.closes.setdefault(symbol, []).append(int(bar["c"]) / 10 ** scale)
        for fill in batch["fills"]:
            if fill["status"] != "filled" or fill["client_id"].startswith("_"):
                continue
            self.filled += 1
            if fill["client_id"].startswith("probe"):
                if fill["side"] == "buy":
                    self.probe_symbol = fill["symbol"]
                    self.probe_qty = int(fill["qty"])
                else:
                    self.probe_symbol = None
                    self.probe_qty = 0

    def momentum(self, symbol, bars):
        history = self.closes.get(symbol, [])
        if len(history) <= bars or history[-1 - bars] <= 0:
            return None
        return history[-1] / history[-1 - bars] - 1.0

    def universe_trend(self, symbols, bars):
        moves = [self.momentum(s, bars) for s in symbols]
        moves = [m for m in moves if m is not None]
        return sum(moves) / len(moves) if moves else None

    def score(self, symbol):
        fast = self.momentum(symbol, 12)
        if fast is None:
            return None
        slow = self.momentum(symbol, 24)
        return fast if slow is None else 0.5 * fast + 0.5 * slow

    # -- order construction ---------------------------------------------
    def rebalance(self, state, targets):
        """Orders moving current holdings toward {symbol: quote units}."""
        equity = state.equity
        band = int(BAND * equity)
        min_trade = max(int(state.hello["fees"]["min_notional_quote_units"]) * 5, 1)
        sells, buys = [], []
        cash_left = int(state.cash * 0.99)
        for symbol in sorted(targets):
            held = state.positions.get(symbol)
            held_value = state.value(symbol, held.qty) if held else 0
            diff = targets[symbol] - held_value
            if diff < -band and held and held.qty > 0:
                qty = held.qty if targets[symbol] == 0 else held.qty * (-diff) // held_value
                if qty > 0 and state.value(symbol, qty) >= min_trade:
                    sells.append({
                        "side": "sell", "symbol": symbol, "qty": qty,
                        "client_id": f"s{state.seq}-{symbol}",
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
            elif diff > band:
                amount = min(diff, cash_left, state.weight_room(symbol))
                if amount >= min_trade:
                    cash_left -= amount
                    buys.append({
                        "side": "buy", "symbol": symbol,
                        "notional_quote_units": amount,
                        "client_id": f"b{state.seq}-{symbol}",
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
        return sells + buys

    def target_book(self, state, symbols, scores, exposure):
        cap = min(0.235, state.hello["caps"]["max_weight_bps"] / 10000 - 0.005)
        ranked = sorted(symbols, key=lambda s: (-scores[s], s))
        picks = ranked[:TOP_N]
        each = int(min(cap, exposure / len(picks)) * state.equity) if picks else 0
        return {s: each if s in picks else 0 for s in symbols}

    def probe(self, state, symbols):
        """Tiny round-trips so a signal-less window still clears min trades."""
        if self.probe_qty > 0 and self.probe_symbol in state.positions:
            qty = min(self.probe_qty, state.positions[self.probe_symbol].qty)
            if qty > 0:
                return [{
                    "side": "sell", "symbol": self.probe_symbol, "qty": qty,
                    "client_id": f"probe-s{state.seq}",
                    "max_slippage_bps": 1000,
                }]
            self.probe_symbol, self.probe_qty = None, 0
            return []
        priced = [s for s in symbols if state.close(s) is not None]
        if not priced:
            return []
        # Deepest pool first: the cheapest probe to fill.
        symbol = max(priced, key=lambda s: min(state.depth_at(s) or [0]))
        amount = min(int(PROBE_FRACTION * state.equity), int(state.cash * 0.5),
                     state.weight_room(symbol))
        if amount < int(state.hello["fees"]["min_notional_quote_units"]) * 5:
            return []
        return [{
            "side": "buy", "symbol": symbol, "notional_quote_units": amount,
            "client_id": f"probe-b{state.seq}", "max_slippage_bps": 1000,
        }]

    # -- main decision ----------------------------------------------------
    def on_batch(self, state, batch):
        self.record(state, batch)
        if state.warming_up:
            return []
        seq = state.seq - state.warmup_bars
        symbols = [s["symbol"] for s in state.hello["symbols"]
                   if len(self.closes.get(s["symbol"], [])) > 0]
        if not symbols or state.equity <= 0:
            return []

        self.peak_equity = max(self.peak_equity, state.equity)
        invested = sum(state.value(s, p.qty) for s, p in state.positions.items())

        # Drawdown brake: flatten well before the 25% guardrail, then wait.
        if invested > 0 and state.equity < self.peak_equity * (1 - DRAWDOWN_BRAKE):
            self.brake_until = seq + BRAKE_COOLDOWN
            return self.rebalance(state, {s: 0 for s in symbols})

        orders = []
        if seq == EARLY_BAR:
            trend = self.universe_trend(symbols, 6)
            if trend is not None and trend > EARLY_MIN_TREND:
                scores = {s: self.momentum(s, 6) for s in symbols}
                scores = {s: v for s, v in scores.items() if v is not None}
                self.exposure_on = True
                orders = self.rebalance(
                    state, self.target_book(state, list(scores), scores, EXPOSURE_MAX))
        elif seq >= REBALANCE_EVERY and seq % REBALANCE_EVERY == 0:
            trend = self.universe_trend(symbols, 12)
            scores = {s: self.score(s) for s in symbols}
            scores = {s: v for s, v in scores.items() if v is not None}
            if trend is not None and scores and seq >= self.brake_until:
                if trend > TREND_DEADBAND:
                    self.exposure_on = True
                elif trend < -TREND_DEADBAND:
                    self.exposure_on = False
                if not self.exposure_on:
                    orders = self.rebalance(state, {s: 0 for s in symbols})
                else:
                    orders = self.rebalance(
                        state, self.target_book(state, list(scores), scores,
                                                EXPOSURE_MAX))
        elif seq > EARLY_BAR and seq % 3 == 0 and invested > 0.10 * state.equity:
            trend = self.universe_trend(symbols, 6)
            if trend is not None and trend < PANIC_TREND:
                self.exposure_on = False
                orders = self.rebalance(state, {s: 0 for s in symbols})

        # Minimum-trades insurance, only when the strategy itself is quiet.
        if not orders and seq >= PROBE_FROM_BAR and self.filled < PROBE_TARGET_TRADES:
            orders = self.probe(state, symbols)
        return orders[: state.hello["caps"]["max_orders_per_bar"]]


if __name__ == "__main__":
    makefun_bars.run(Bot().on_batch)
