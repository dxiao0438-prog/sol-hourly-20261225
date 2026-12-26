[![make.fun](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-3554cf3e.svg)](https://make.fun/c/u-anhtan7d123-hourly-solana-trading-3554cf3e)
[![rank](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-3554cf3e/dxiao0438-prog/sol-hourly-20261225/rank.svg)](https://make.fun/c/u-anhtan7d123-hourly-solana-trading-3554cf3e)
[![reward](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-3554cf3e/dxiao0438-prog/sol-hourly-20261225/reward.svg)](https://make.fun/c/u-anhtan7d123-hourly-solana-trading-3554cf3e)

# Hourly Solana Trading Bot

Entry for [make.fun `Hourly Solana Trading Bot Challenge (Dec 23)`](https://make.fun/c/u-anhtan7d123-hourly-solana-trading-3554cf3e):
a deterministic Python bot for the `agent-fun/bars-replay/v1` hourly-bars
replay over FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF, scored by
net PnL against the buy-and-hold baseline.

## Strategy

Cross-sectional momentum with a market-regime exposure switch:

- Each symbol is scored by trailing momentum: 12h, blended 50/50 with
  24h once that much history exists.
- The equal-weight 12h trend of the whole universe switches total
  exposure: near-full (96%) while it is up, all cash while it is down,
  with a small deadband so a flat trend does not flip the book. That is
  how the bot tries to beat buy-and-hold in a falling window instead of
  riding it down. An early entry at bar 6 fires only on a strong 6h
  uptrend; a 6h drop beyond -3.5% between rebalances exits everything.
- Only the top few symbols are held, each under the 25% weight cap, with a
  cash buffer kept so rotation buys are never waiting on sell proceeds
  (which cannot fund a buy in the same reply).
- Rebalancing happens on a fixed hourly cadence with a no-trade band, so
  fees (10 bps) and modelled slippage/pool impact are paid only when the
  target actually moved; a per-position stop exits a holding that falls
  sharply from its entry.
- Order size is checked against the pool depth the bars carry
  (`impact_bps`), and `max_slippage_bps` is kept tight enough to refuse a
  fill that gaps far from the close the decision was made on.

The bot is fully deterministic: no clock, no environment, no randomness,
standard library only. Two runs produce byte-identical replies.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the official `agent-fun/bars-replay/v1` Python
  SDK from the competition kit, vendored unchanged; `main.py` puts
  `vendor/` on `sys.path` because the grader runs `python3 -P -s`.
- `LICENSE` — MIT.

## Run locally

Grade it on the dev window with the kit's CLI (from the unpacked kit):

```
node cli/makefun.mjs grade-local --kit . --bot <this repository> --driver process --worktree
```

Paper trading only: the bot speaks the replay protocol on stdin/stdout and
never touches a real account, key or network.
