# Pump paper sprint, dec 16

[![make.fun contest](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)
[![contest rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/gagbe88/pump-paper-sprint-dec16/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)
[![contest reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/gagbe88/pump-paper-sprint-dec16/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)

A paper trading bot for the make.fun contest u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911. The bot watches every coin the replay creates and keeps its real SOL reserves, its trade count, its buy and sell flow, the distinct wallets buying it and its recent price path. It buys a coin only while that coin is alive and still being bought: several distinct buyers inside the last twelve trades, buys well ahead of sells, a fresh trade in the last ten slots, and a price between three and twenty five percent under its own recent peak so the entry is a resumption rather than a spike. Each buy is 0.02 SOL, or 0.05 SOL on a coin deep enough for the market cap of one percent of real reserves to allow it, and every position leaves on a trailing stop armed at ten percent, a hard stop at twelve percent, a flow reversal exit that gives up on a green position once six recent trades are mostly sells, or a time and stagnation exit, which keeps the five slots turning over. Orders are guarded against the position cap, orders already in flight, completed curves and free cash. On the dev window the bot fills 614 orders over 155 coins and 308 round trips, wins 45 percent of them, keeps maximum drawdown at three percent and meets every guardrail, but its net PnL is about a quarter of a SOL below the starting cash. The reason is honest and visible in the data: with two slots of latency every entry lands after the pump that triggered it, and the 1.25 percent round trip curve fee plus the per order transaction fee is not recovered by the small edge that remains. The bot is kept as a correctness first reference for that finding rather than a profitable strategy.

## Files

- `main.py`: the strategy. It answers each batch with buy and sell orders and nothing else.
- `vendor/makefun_bot.py`: the contest kit's Python shim, copied byte for byte from the kit so the
  protocol handling stays out of authorship counts. Do not edit it.

## Running it

The grader runs `python3 -P -s main.py` with the kit's harness on the other end of stdin and
stdout, so there is nothing to install and no network, clock or random source is used. To grade it
locally, with Docker available:

```
node cli/makefun.mjs grade-local --kit <kit dir> --bot <this repo> --driver docker --worktree
```

## Notes on the strategy

- Entry signal: distinct buying wallets in the last 12 trades, buy share of those trades, freshness
  of the last trade, distance from the recent peak price, and real reserves at least 3 SOL so the
  market's 1 percent cap leaves room for a 0.02 SOL order.
- Exits: trailing stop armed at plus 10 percent and giving back 8, hard stop at minus 12 percent,
  a flow reversal exit that leaves a position while it is still green once 3 or fewer of its last
  6 trades are buys, a 300 slot stagnation exit and a 1200 slot time exit. The whole position is
  sold with the held token amount.
- Sizing: 0.02 SOL, raised to 0.05 SOL on coins with at least 20 SOL of real reserves, always
  trimmed by the market cap and by free cash.
