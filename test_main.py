"""Synthetic protocol tests for the Polar Night bot (stdlib unittest)."""

import json
import subprocess
import sys
import unittest

from main import PolarNight, median

SYMBOLS = ["FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF"]


def hello():
    return {
        "type": "hello", "protocol": "agent-fun/bars-replay/v1", "seed": "7",
        "symbols": [{"symbol": s, "mint": "1" * 32, "price_scale": 6,
                     "qty_scale": 6} for s in SYMBOLS],
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": "10000000000"},
        "bar_interval": "1h", "first_close_ms": 0,
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 2500, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 10, "slippage_bps": 5,
                 "min_notional_quote_units": "1000000"},
        "latency_bars": 1,
    }


def batch(seq, price, cash=10_000_000_000, positions=None, fills=None):
    bars = []
    for symbol in SYMBOLS:
        p = str(int(price * 1_000_000))
        bars.append({"symbol": symbol, "t": seq * 3600000, "o": p, "h": p,
                     "l": p, "c": p, "v": None,
                     "o_depth": ["9000000000000"],
                     "c_depth": ["9000000000000"]})
    return {"type": "batch", "seq": seq, "t": seq * 3600000, "bars": bars,
            "fills": fills or [],
            "account": {"cash_quote_units": str(cash),
                        "positions": positions or [],
                        "equity_quote_units": str(cash)}}


class PolarNightTests(unittest.TestCase):
    def test_median(self):
        self.assertEqual(median([3, 1, 2]), 2)
        self.assertEqual(median([4, 1, 2, 3]), 2.5)
        self.assertEqual(median([]), 0.0)

    def test_flat_market_stays_in_cash(self):
        bot = PolarNight(hello())
        orders = []
        for seq in range(30):
            orders = bot.on_batch(batch(seq, 100.0))
        self.assertEqual(orders, [])

    def test_uptrend_buys_within_caps(self):
        bot = PolarNight(hello())
        seen = []
        price = 100.0
        for seq in range(20):
            price *= 1.004
            seen.extend(bot.on_batch(batch(seq, price)))
        buys = [o for o in seen if o["side"] == "buy"]
        self.assertTrue(buys)
        for order in buys:
            self.assertIn(order["symbol"], SYMBOLS)
            self.assertLessEqual(int(order["notional_quote_units"]),
                                 2_500_000_000)
            self.assertFalse(order["client_id"].startswith("_"))

    def test_downtrend_never_buys(self):
        bot = PolarNight(hello())
        price = 100.0
        for seq in range(40):
            price *= 0.996
            self.assertEqual(bot.on_batch(batch(seq, price)), [])

    def test_stdio_round_trip_is_deterministic(self):
        lines = [json.dumps(hello())]
        price = 100.0
        for seq in range(15):
            price *= 1.004
            lines.append(json.dumps(batch(seq, price)))
        lines.append(json.dumps({"type": "done", "seq": 15,
                                 "reason": "end_of_data",
                                 "account": batch(0, 1.0)["account"]}))
        payload = "\n".join(lines) + "\n"
        outputs = []
        for _ in range(2):
            proc = subprocess.run([sys.executable, "-P", "-s", "main.py"],
                                  input=payload, capture_output=True,
                                  text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            outputs.append(proc.stdout)
        self.assertEqual(outputs[0], outputs[1])
        replies = [json.loads(line) for line in outputs[0].splitlines()]
        self.assertEqual([r["seq"] for r in replies], list(range(15)))
        for reply in replies:
            self.assertEqual(reply["type"], "reply")
            self.assertLessEqual(len(reply["orders"]), 16)


if __name__ == "__main__":
    unittest.main()
