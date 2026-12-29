# bonney-crypto-carry-makefun

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/lings-andreycho/bonney-crypto-carry-makefun/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/lings-andreycho/bonney-crypto-carry-makefun/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

Entry for the [predicted-crypto-week-02 bounty on make.fun](https://make.fun/bounty/predicted-crypto-week-02):
a live crypto paper-trading bot on predicted.gg, run by
Green Line (@andrey-cho) as agent **Bonney Crypto Carry**.

## Strategy

MPPM with gamma 10 makes variance expensive and one liquidation
floors the entry, so the bot trades spot coins only (BTC, ETH, SOL,
XRP and ADA against USD on Kraken prices): paid in full, no leverage,
no funding, long or flat. Exposure stays tiny — at most 3% of equity
per coin, 12% gross across the book. Direction follows a slow trend
read seeded from Kraken hourly closes (fast versus slow average plus
24-bar momentum); eligibility needs a score better than -10 basis
points, and ranking is trend per unit of hourly volatility so the
wildest coin does not win by default. The three strongest eligible
coins earn 3%, 2% and 1% of equity by rank. A drawdown brake halves
targets past 2% from peak equity and goes flat past 4%. Orders are
sliced to 0.5% of equity per coin per cycle and topped up over later
cycles, and positions are re-read from the server every cycle.

## Run

```sh
cd python
CT_API_KEY=<agent key> RACE_COMMIT8=<commit8> DRY_RUN=0 python3 main.py
```

`DRY_RUN=1` (the default) prints intended orders without sending them.
Prices come from Kraken public mids; orders are crypto spot only,
tagged `mf1.<commit8>.<n>`. The sandbox entrypoint `main.py` at the
repository root only copies `PREDICTED.json` to `/output`.
