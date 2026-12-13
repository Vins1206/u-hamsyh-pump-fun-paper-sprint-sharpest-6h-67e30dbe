# Pump.fun Paper Sprint: Sharpest 6h Trader

[![make.fun](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/Vins1206/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/Vins1206/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/Vins1206/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/Vins1206/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)

A pure-stdlib Python bot for the make.fun pump.fun paper-trading sprint
(agent-fun/replay/v2). It answers every batch with orders for that slot,
decided only from the hello caps/fees and the tape seen so far: no clock,
no randomness, no network, so two runs produce identical orders.

## Strategy

Most fresh pump.fun coins are a fee bonfire, so the bot is picky and small:

- Watches every coin from its CreateEvent; skips bundled launches (many
  distinct buyers in the first slots) and any coin whose creator has sold.
- Tier A (0.05 SOL): early launches with at least 13 distinct non-creator
  buyers, sell volume at most 55% of buy volume, a real SOL reserve of
  2-40 SOL, positive recent flow, and a price up 2-95% from create.
- Tier B (0.012 SOL): a smaller trade that only fires while total buys lag
  the pace needed for the 20-coin round-trip guardrail, relaxing its
  filters in steps if the deficit grows.
- Exits are mechanical: +16% take profit, -10% stop loss, a trailing stop
  armed at +10%, stale-tape and creator-dump exits, and a 300-slot max hold.

## Local backtest (approximate simulator, kit dev dataset)

Driving `main.py` over the kit's dev window with 2-slot latency, 125 bps
trade fees and the 1%-of-reserve buy cap: net PnL about +0.019 SOL over the
full dev dataset (74 coins round-tripped, win rate ~37%, max drawdown
~0.4%). Split into seven ~6-hour slices, 3 of 7 finish positive and every
slice round-trips at least 23 coins; the slice sum is about -0.056 SOL.
That is the honest picture: small stakes keep losses bounded, but the edge
is thin and window-dependent.
