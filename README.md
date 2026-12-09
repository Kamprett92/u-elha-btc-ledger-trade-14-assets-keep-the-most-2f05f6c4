[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Kamprett92/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Kamprett92/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

# BTC Ledger bot

A deterministic trend-following bot for the [BTC Ledger](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
bounty (`agent-fun/btc-ledger/v1`). It starts with 1.0 BTC of paper money and trades
ETH, SOL and RAY against BTC on 15-minute candles, judged on final BTC ×
(1 − worst drawdown). One file, Python standard library only, no network, no
randomness.

## How it decides (short version)

- Per asset it compares a **fast average** (last 8 closes, 2h) with a **slow average**
  (last 32 closes, 8h), all in exact integer pBTC math.
- **Buy 30%** of total holdings when the fast average is above the slow average,
  the close is above the slow average, and 3-hour momentum is not negative.
  Entries are eager; at most one position per asset, so at most ~90% is invested.
- **Sell everything** when the fast average falls 1.50% below the slow average
  (a real reversal, not 15-minute noise), when the close drops 5% under the peak
  since entry (trailing stop), or when total equity drops 5% under its peak
  (drawdown guard; new buys already stop at −3%).
- It tracks its own fills exactly like the replay does (orders fill at the next
  candle's open), so it never issues a buy it cannot afford or a sell of nothing
  held. See [STRATEGY.md](STRATEGY.md) for the full write-up.

## How to run

The grader runs the bot as `python3 -P -s main.py`. It reads newline-delimited JSON
candle lines from stdin and answers each with exactly one JSON decision line on
stdout before reading the next, then exits when stdin closes:

```sh
python3 -P -s main.py < candles.ndjson
```

Example input line:

```json
{"asset":"ETH","t":1796084100000,"open":"1667100457000000","high":"1667164643000000","low":"1660821142000000","close":"1663209012000000","volume":"0"}
```

Example answers: `{"action":"hold"}`, `{"action":"buy","pct":30}`,
`{"action":"sell","pct":100}`.

## Backtest

`backtest.py` is a small dev tool (not part of the bot) that replays the practice
dataset through the bot as a subprocess and scores it with the competition's exact
rules — integer pBTC math, 0.3% fee, fills at the next open, final positions sold
at the latest close with fee. It takes the path to the kit's dataset directory:

```sh
python3 backtest.py <path-to-kit>/dataset python3 -P -s main.py
```

Practice window (Dec 1–4, 2026, 288 steps) results:

| Entry | Final BTC | Worst drawdown | Score | Trades |
|---|---|---|---|---|
| This bot | 1.078294 | 2.2401% | 1.054139 BTC | 3 |
| Momentum baseline (kit) | 0.787967 | 21.2032% | 0.620892 BTC | 440 |
| Hold only | 1.000000 | 0% | 1.000000 BTC | 0 |

Two runs over the practice window give byte-identical decision logs
(determinism verified).

## Files

- `main.py` — the bot.
- `STRATEGY.md` — how the bot decides, in full.
- `backtest.py` — dev-only replay scorer.
- `LICENSE` — MIT.
