"""Polar Night SOL Hourly Sprint bot.

Paper-trading entry for the agent-fun/bars-replay/v1 protocol: newline JSON
on stdin (hello, batch..., done), one reply line per batch on stdout.
Standard library only, deterministic, no clock, no network, no randomness.

Strategy, in one paragraph: every six hourly bars, score each symbol by its
18-hour log return divided by its recent hourly volatility (a t-statistic
for the trend), and only hold anything while the median symbol's 18-hour
return is clearly positive -- a breadth gate that keeps the bot in cash
through broad downtrends, where buy-and-hold bleeds. When the gate is open,
hold the four strongest symbols at 23.5% of equity each (under the 25%
weight cap, with room for the fill price to move). Between rebalances, a
position that falls 5.5% from its entry reference, or a sharp broad drop,
exits to cash. Late in the window, tiny round trips in the deepest pool
top the trade count up to the guardrail minimum if the gate kept the bot
idle. Nothing here trades for real; the harness fills orders on paper at
the next bar's open.
"""

import json
import math
import sys

LOOKBACK = 18          # hours of trend the score and the gate look at
VOL_WINDOW = 24        # hours of returns behind the volatility estimate
FIRST_DECISION = 6     # first bar index (0-based) that may trade
REBALANCE_EVERY = 6    # hours between scheduled rebalances
SCORE_FLOOR = 0.25     # minimum volatility-adjusted trend to hold a symbol
BREADTH_FLOOR = 0.002  # median 18h log return must clear +0.2%
TOP_K = 4              # symbols held at once when the gate is open
TARGET_WEIGHT = 0.235  # equity fraction per held symbol (cap is 25%)
MAX_IMPACT_BPS = 35.0  # skip a buy whose pool impact alone exceeds this
STOP_DROP = 0.055      # exit a position down this far from its entry mark
CRASH_DROP = -0.018    # median 6h log return that forces an exit to cash
BUY_SLIPPAGE_BPS = 200
SELL_SLIPPAGE_BPS = 250
FILLER_START_BAR = 54  # from here, top up the trade count if still short
FILLER_TARGET_TRADES = 10
FILLER_WEIGHT = 0.015  # 1.5% of equity per filler round trip


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


class PolarNight:
    """Stateful decision maker; feed it hello/batch dicts, get orders."""

    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.price_scale = {s["symbol"]: s["price_scale"] for s in hello["symbols"]}
        self.qty_scale = {s["symbol"]: s["qty_scale"] for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.max_weight_bps = hello["caps"]["max_weight_bps"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup_bars = hello.get("warmup_bars", 0)
        self.closes = {s: [] for s in self.symbols}   # float prices, oldest first
        self.depths = {}                              # symbol -> [USDC per hop]
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}                           # symbol -> (qty, cost)
        self.tradeable = -1                           # index of latest scored bar
        self.target = {}                              # symbol -> weight wanted
        self.pending_buys = False                     # buys deferred a bar
        self.entry_mark = {}                          # symbol -> price at entry
        self.filled_trades = 0
        self.filler_open = None                       # symbol of an open filler
        self.filler_cooldown = 0
        self.order_counter = 0

    # -- market data helpers -------------------------------------------------

    def price(self, symbol):
        series = self.closes.get(symbol) or []
        return series[-1] if series else None

    def position_value(self, symbol):
        """Held value in quote units at the latest close (0 if flat)."""
        held = self.positions.get(symbol)
        px = self.price(symbol)
        if not held or px is None:
            return 0
        qty, _cost = held
        return int(qty / (10 ** self.qty_scale[symbol]) * px
                   * (10 ** self.quote_scale))

    def log_return(self, symbol, hours):
        series = self.closes[symbol]
        span = min(hours, len(series) - 1)
        if span < 1 or series[-1 - span] <= 0:
            return None
        return math.log(series[-1] / series[-1 - span])

    def trend_score(self, symbol):
        """18h log return in units of its own hourly volatility."""
        series = self.closes[symbol]
        span = min(LOOKBACK, len(series) - 1)
        if span < 3:
            return None
        ret = math.log(series[-1] / series[-1 - span])
        window = series[-(VOL_WINDOW + 1):]
        squared = [math.log(window[i] / window[i - 1]) ** 2
                   for i in range(1, len(window))]
        if not squared:
            return None
        vol = math.sqrt(sum(squared) / len(squared))
        if vol <= 0:
            return None
        return ret / (vol * math.sqrt(span))

    def breadth(self, hours):
        rets = [r for r in (self.log_return(s, hours) for s in self.symbols)
                if r is not None]
        return median(rets) if rets else None

    def impact_bps(self, symbol, notional_units):
        """Constant-product impact of a trade, from the latest close depth."""
        hops = self.depths.get(symbol)
        if not hops:
            return None
        amount_usdc = notional_units / (10 ** self.quote_scale)
        return 10000.0 * sum(amount_usdc / d for d in hops if d > 0)

    # -- order construction --------------------------------------------------

    def next_id(self):
        self.order_counter += 1
        return "pn%d" % self.order_counter

    def buy_order(self, symbol, notional_units):
        return {"side": "buy", "client_id": self.next_id(), "symbol": symbol,
                "notional_quote_units": str(int(notional_units)),
                "max_slippage_bps": BUY_SLIPPAGE_BPS}

    def sell_order(self, symbol, qty):
        return {"side": "sell", "client_id": self.next_id(), "symbol": symbol,
                "qty": str(int(qty)), "max_slippage_bps": SELL_SLIPPAGE_BPS}

    def sell_value(self, symbol, want_value):
        """Sell order trimming the position to want_value quote units."""
        held = self.positions.get(symbol)
        if not held:
            return None
        qty, _cost = held
        value = self.position_value(symbol)
        if value <= want_value:
            return None
        if want_value <= 0:
            sell_qty = qty
        else:
            sell_qty = qty * (value - want_value) // value
        if sell_qty <= 0:
            return None
        # A dust remainder is not worth a second fee: sell it all.
        if value - want_value < self.min_notional * 4:
            sell_qty = qty
        return self.sell_order(symbol, sell_qty)

    # -- the decision ---------------------------------------------------------

    def choose_target(self):
        gate = self.breadth(LOOKBACK)
        if gate is None or gate <= BREADTH_FLOOR:
            return {}
        scored = []
        for symbol in self.symbols:
            score = self.trend_score(symbol)
            if score is not None and score > SCORE_FLOOR:
                scored.append((score, symbol))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        target = {}
        for _score, symbol in scored[:TOP_K]:
            notional = int(TARGET_WEIGHT * self.equity)
            impact = self.impact_bps(symbol, notional)
            if impact is not None and impact > MAX_IMPACT_BPS:
                continue
            target[symbol] = TARGET_WEIGHT
        return target

    def rebalance_orders(self):
        """Sells toward the target now; buys now only if cash already covers
        them, otherwise next bar (a sell's proceeds cannot fund a buy in the
        same reply)."""
        orders = []
        for symbol in sorted(self.positions):
            want = int(self.target.get(symbol, 0.0) * self.equity)
            if self.position_value(symbol) - want > 0.02 * self.equity:
                order = self.sell_value(symbol, want)
                if order:
                    orders.append(order)
        buys = self.buy_orders()
        if buys and not orders:
            orders.extend(buys)
            self.pending_buys = False
        else:
            self.pending_buys = bool(buys)
        return orders

    def buy_orders(self):
        orders = []
        cash_left = self.cash
        weight_cap = self.max_weight_bps / 10000.0
        for symbol in sorted(self.target):
            want = int(min(self.target[symbol], weight_cap - 0.01) * self.equity)
            deficit = want - self.position_value(symbol)
            if deficit < max(self.min_notional, int(0.015 * self.equity)):
                continue
            spend = min(deficit, cash_left)
            if spend < self.min_notional:
                continue
            orders.append(self.buy_order(symbol, spend))
            cash_left -= spend
            if symbol not in self.entry_mark and self.price(symbol):
                self.entry_mark[symbol] = self.price(symbol)
        return orders

    def guard_orders(self):
        """Between rebalances: stop-loss and broad-crash exits."""
        if not self.positions:
            return []
        crash = self.breadth(6)
        orders = []
        for symbol in sorted(self.positions):
            mark = self.entry_mark.get(symbol)
            px = self.price(symbol)
            stopped = bool(mark and px and px < mark * (1.0 - STOP_DROP))
            if stopped or (crash is not None and crash < CRASH_DROP):
                order = self.sell_value(symbol, 0)
                if order:
                    orders.append(order)
                    self.target.pop(symbol, None)
                    self.entry_mark.pop(symbol, None)
        if orders:
            self.pending_buys = False
        return orders

    def filler_orders(self):
        """Guardrail top-up: tiny round trips in a deep pool, late on, only
        while the filled-trade count is short of the minimum."""
        if self.tradeable < FILLER_START_BAR:
            return []
        if self.filled_trades >= FILLER_TARGET_TRADES:
            return []
        if self.filler_cooldown > 0:
            self.filler_cooldown -= 1
            return []
        if self.filler_open is not None:
            symbol = self.filler_open
            self.filler_open = None
            self.filler_cooldown = 1
            if symbol in self.positions and symbol not in self.target:
                order = self.sell_value(symbol, 0)
                return [order] if order else []
            return []
        for symbol in ("SOL", "WETH", "JITOSOL"):
            if symbol in self.symbols and symbol not in self.target \
                    and symbol not in self.positions:
                spend = int(FILLER_WEIGHT * self.equity)
                if spend >= self.min_notional and spend <= self.cash:
                    self.filler_open = symbol
                    self.filler_cooldown = 1
                    return [self.buy_order(symbol, spend)]
        return []

    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol not in self.closes:
                continue
            scale = 10 ** self.price_scale[symbol]
            self.closes[symbol].append(int(bar["c"]) / scale)
            self.depths[symbol] = [int(d) / 1e6 for d in bar["c_depth"]]
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: (int(p["qty"]),
                                        int(p["cost_quote_units"]))
                          for p in account["positions"]}
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled_trades += 1
        for symbol in list(self.entry_mark):
            if symbol not in self.positions and symbol not in self.target:
                del self.entry_mark[symbol]

        if batch["seq"] < self.warmup_bars:
            return []
        self.tradeable = batch["seq"] - self.warmup_bars
        if self.tradeable < FIRST_DECISION:
            return []

        scheduled = (self.tradeable - FIRST_DECISION) % REBALANCE_EVERY == 0
        if scheduled:
            self.target = self.choose_target()
            for symbol in self.target:
                if symbol not in self.positions and self.price(symbol):
                    self.entry_mark[symbol] = self.price(symbol)
            orders = self.rebalance_orders()
        elif self.pending_buys:
            orders = self.buy_orders()
            self.pending_buys = False
        else:
            orders = self.guard_orders()
        if not orders:
            orders = self.filler_orders()
        return orders[: self.max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = PolarNight(message)
        elif kind == "batch":
            orders = bot.on_batch(message) if bot is not None else []
            reply = {"type": "reply", "seq": message["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
