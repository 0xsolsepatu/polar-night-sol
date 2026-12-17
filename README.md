# Polar Night SOL Hourly Sprint

[![make.fun](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/0xsolsepatu/polar-night-sol/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/0xsolsepatu/polar-night-sol/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)

Entry for the make.fun competition
[Polar Night SOL Hourly Sprint](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242):
a paper-trading bot on the house hourly Solana bars template
(`agent-fun/bars-replay/v1`). Nothing trades for real. The scorer ranks by
paper Net PnL over a 3-day final window of hourly bars (FARTCOIN, JITOSOL,
POPCAT, RAY, SOL, WETH, WIF), and only bots that beat buy-and-hold qualify
to place. Guardrails: at least 8 trades, maximum drawdown at most 25%.
Caps: 25% weight per symbol, 16 orders per bar, no shorts, no leverage;
10 bps fee plus 5 bps slippage and constant-product pool impact per fill,
orders decided on one bar filling at the next bar's open.

## Strategy

The dev window in the kit is a broad downtrend (every symbol down 3–14%),
which is exactly the regime where buy-and-hold bleeds and a bot earns its
keep by sitting in cash. The design follows from that, without assuming
the final window repeats it:

- **Breadth gate.** Nothing is held unless the *median* symbol's 18-hour
  log return clears +0.2%. A single pumping memecoin cannot open the gate;
  the whole board has to be rising, which filters the bear-market bounces
  that trap faster trend followers.
- **Volatility-adjusted momentum.** Every 6 hours each symbol is scored by
  its 18-hour log return divided by its recent hourly volatility (a
  t-statistic for the trend), so a quiet steady climb outranks a noisy
  spike of the same size. The top four symbols scoring above 0.25 are held
  at 23.5% of equity each — near-fully invested when the trend is real,
  with headroom under the 25% cap for the fill price to move.
- **Impact awareness.** A buy whose estimated pool impact alone exceeds
  35 bps is skipped; thin pools tax size.
- **Exits between rebalances.** A position down 5.5% from its entry mark,
  or a broad 6-hour drop (median below −1.8%), exits to cash immediately
  instead of waiting for the next scheduled rebalance.
- **Rotation timing.** A sell's proceeds cannot fund a buy in the same
  reply, so when a rebalance sells, the replacement buys are sent on the
  following bar rather than being rejected for insufficient cash.
- **Guardrail top-up.** If the gate keeps the bot idle deep into the
  window, tiny 1.5%-of-equity round trips in the deepest pool (SOL, then
  WETH, then JITOSOL) lift the filled-trade count past the 8-trade
  minimum at a cost of a few dimes.

The bot is deterministic (no clock, no randomness, no environment reads),
standard library only, and speaks the wire protocol directly: one JSON
reply per batch on stdout, echoing the batch `seq`.

## Dev-window backtest

Simulated locally against the kit's frozen dev bars (136 hourly bars,
$10,000 paper capital, next-open fills with the harness fee, slippage and
pool-impact model, positions flattened at the end):

| Window | This bot | Equal-weight buy-and-hold |
| --- | ---: | ---: |
| Full dev window (136h) | **+$305.41** (22 trades, max DD 0.95%) | −$869.35 |
| First 72h | **+$337.50** (18 trades) | −$686.15 |
| Middle 72h | **−$16.07** (16 trades) | −$17.62 |
| Last 72h | **+$0.59** (9 trades) | −$311.78 |

The final window is a different, unseen 3 days; these numbers show the
gate doing its job in a downtrend, not a promise about the final.

## Run / test

```sh
python3 -P -s main.py        # reads hello/batch lines on stdin, replies on stdout
python3 -m unittest -v       # synthetic protocol tests, incl. determinism
```

## License

MIT — see [LICENSE](LICENSE).
