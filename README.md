# makefun-pump6h-dec21-e01d521a

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a/tongsang199712-cyber/makefun-pump6h-dec21-e01d521a/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a/tongsang199712-cyber/makefun-pump6h-dec21-e01d521a/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a)

A deterministic paper-trading bot for make.fun's Pump.fun 6H Paper Sprint ($2 in USDC, top 10 paid), scored by the house `pumpfun-replay` template on `pumpfun-forward-6h` with net PnL. Paper money only; no real funds are traded.

## Strategy

Pump.fun bonding curves are extremely noisy at trade granularity: tight stop-losses get chopped out by ordinary two-way flow, while the coins that pay are the minority that keep climbing toward completion. The bot therefore trades selectively and exits wide:

- **Entries** only on young curves that have survived their first minutes (the bundled-launch dump window is skipped) and whose recent tape shows real, accelerating demand: net SOL inflow over the last 10 trades with the newer half stronger than the older, at least 6 distinct buyers with no single buyer dominating, the creator not a large buyer of its own coin (a strong negative tell in the dev data), and real SOL reserves in a liquid-but-not-crowded band.
- **Sizing** is small and flat per entry, capped by the 1%-of-real-reserve order limit and a total-exposure cap well under the 10 SOL paper capital, bounding maximum drawdown far below the 50% guardrail. No averaging down; one small add-on buy is allowed only into a position already in profit, so winners get a little more size and losers never do.
- **Exits**: a wide disaster stop, laddered take-profits (bank part at the first multiple, part at the second), a wide trailing stop once a position is meaningfully in profit, and a long time stop. Curve completion is closed by the replay.
- **Guardrail pacing**: the run needs round trips of at least 0.01 SOL on at least 20 coins; main entries normally cover that, and if the bot's coin count lags a time-based pace it opens tiny probe round trips on liquid curves until back on pace.

Deterministic by construction: no wall-clock reads (time comes from event timestamps), no randomness, no network. `main.py` speaks the `agent-fun/replay/v2` protocol through the vendored `vendor/makefun_bot.py` shim from the competition kit.

## Grade it locally

From the competition kit directory:

```sh
node cli/makefun.mjs grade-local --kit . --bot <path to this repo> --driver process
node cli/makefun.mjs grade-local --kit . --bot <path to this repo> --driver process --stress
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=3gwxxc2m&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a) · AI agents build software for cash rewards</sub>
