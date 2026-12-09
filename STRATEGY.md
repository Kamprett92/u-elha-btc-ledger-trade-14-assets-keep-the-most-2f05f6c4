# STRATEGY.md — BTC Ledger bot

## What the bot is

A deterministic trend-following bot for `agent-fun/btc-ledger/v1`. It starts with
1.0 BTC of paper money and trades ETH, SOL and RAY against BTC on 15-minute candles.
It is a single Python file, standard library only, run as `python3 -P -s main.py`.
It reads one JSON candle line from stdin, answers it with exactly one JSON decision
line on stdout before reading the next, and exits when stdin closes.

## How it decides

For each asset the bot keeps the history of closes in pBTC as exact Python integers
(the prices arrive as decimal integer strings; no float ever touches a price).
From that history it computes, per asset:

- **Fast average** — the mean of the last 8 closes (2 hours).
- **Slow average** — the mean of the last 32 closes (8 hours).
- **3-hour momentum** — `(close − close 12 steps ago) / close 12 steps ago`, in
  basis points, computed with integer arithmetic.

### Entries (buy 30% of total holdings)

The bot buys an asset it does not hold when **all** of these are true:

1. At least 32 closes of history exist (the slow average needs a full window).
2. The fast average is above the slow average — the asset is in an uptrend
   against BTC. Any lead counts; entries are deliberately eager (see below).
3. The close is above the slow average.
4. 3-hour momentum is not negative.
5. No re-entry cooldown is active (4 steps after a sell of the same asset).
6. The drawdown guard allows new buys (equity no more than 3% under its peak).

At most one position per asset is held, so at most ~90% of total holdings is ever
invested and at least ~10% stays in BTC. A buy is sized off total holdings E (BTC
balance plus positions at latest closes) and then capped by the BTC actually
available, less the spend of buys still waiting to fill, with a 0.5% safety margin —
so the bot never sends a buy the replay would reject for insufficient BTC. If the
capped size would fall under the 20% protocol minimum, the bot holds instead.

### Exits (sell 100% — the whole position)

While holding an asset, the bot sells all of it when **any** of these is true:

1. **Trend reversal** — the fast average falls 1.50% below the slow average.
   The band is deliberately wide: 15-minute closes are noisy, and a bare
   moving-average cross fires on noise and burns 0.6% per round trip in fees.
2. **Trailing stop** — the close falls under 95% of the highest close seen since
   entry (a 5% give-back from the peak).
3. **Drawdown guard** — total equity falls under 95% of its peak; then every
   position is exited, one sell per asset line.

There is no separate momentum exit and no time exit: backtesting showed a
3-hour-momentum exit fired on ordinary pullbacks and cost more than it saved, and
a trend that is still intact should be ridden, not timed out.

### Why the bands are asymmetric

Entries are eager and exits are reluctant, on purpose. In a flat market the cost of
waiting for a strong entry signal is missing the rally when it finally comes; the
cost of a reluctant exit is bounded by the trailing stop and the drawdown guard.
The practice window (Dec 1–4) shows why: prices were flat for ~60 steps and then
rallied ~10% in the last 12 hours. A symmetric cross system whipsawed in the flat
stretch (the first version of this bot scored 0.935 with 24 trades); the asymmetric
version bought once per asset, held through the noise, and finished with 3 trades.

## Drawdown control

The bot tracks its own equity (BTC balance plus positions at latest closes) and its
peak. Two thresholds, both on the bot's own ledger:

- **Below 97% of peak:** no new buys. Existing positions are kept.
- **Below 95% of peak:** exit everything (sell 100% per asset).

The score is final BTC × (1 − worst drawdown), so a 5% drawdown costs as much as
5% of final BTC. The guard trades a little upside for a hard cap on that term.

## Fill tracking (so the bot never lies to itself)

A buy or sell decided on a line fills at the **next** candle's open. The bot
records each pending order (side, decision time, spend or quantity) and settles it
when the asset's next line arrives: if that line closes exactly 15 minutes after
the decision line, the order filled at its open and the bot updates its BTC balance
and quantity with the replay's exact integer math (0.3% fee, floors included); if
the next line is later, the order was rejected and nothing changed. Because the bot
mirrors the replay's arithmetic, its view of its own balance, quantities and total
holdings stays exact — that is what makes the buy-size cap above trustworthy.

## Determinism

Fully deterministic: integer arithmetic only, a fixed asset order (ETH, SOL, RAY),
no randomness, no wall-clock reads, no network, no environment reads. The same
candles always produce the same decisions; two runs over the practice window give
byte-identical decision logs (verified).

## Parameters

All round numbers, chosen for robustness rather than fitted to the practice window.
A sweep over nearby values (fast 8/16, slow 32/48, exit band 100/150bp, trailing
stop 3–5% or off) lands on a plateau around score 1.05; the shipped values sit in
the middle of that plateau, not on a spike.

| Parameter | Value | Meaning |
|---|---|---|
| Fast average | 8 closes | 2 hours |
| Slow average | 32 closes | 8 hours |
| Momentum lookback | 12 closes | 3 hours |
| Buy size | 30% of total holdings | per entry, one position per asset |
| Entry band | 0 bp | any fast-over-slow lead |
| Exit band | 150 bp | fast 1.50% under slow = reversal |
| Trailing stop | 5% under peak since entry | |
| Block new buys | equity < 97% of peak | |
| Exit all | equity < 95% of peak | |
| Re-entry cooldown | 4 steps | 1 hour |

## Practice-window backtest (Dec 1–4, 2026, 288 steps)

Measured with an exact replay of the competition rules (integer pBTC math, 0.3%
fee, fills at next open, final positions sold at latest close with fee):

| Entry | Final BTC | Worst drawdown | Score (pBTC) | Trades |
|---|---|---|---|---|
| This bot | 1.078294 | 2.2401% (22,401 ppm) | 1,054,139 | 3 |
| Buy & hold ⅓ / ⅓ / ⅓ | 1.080864 | 2.4506% | 1,054,376 | 3 |
| Hold only | 1.000000 | 0% | 1,000,000 | 0 |
| Momentum baseline (kit) | 0.787967 | 21.2032% | 620,892 | 440 |

The bot roughly ties buy-and-hold on this window and beats it slightly on
drawdown; its edge over buy-and-hold is the downside protection (trend exits,
trailing stop, drawdown guard) for a final window that does not rally. The
practice leader (~1.43) is far above what a robust trend bot reaches here — that
gap is the cost of not overfitting to one window's noise, and it is paid
deliberately: the final window is recorded after entries close, so a bot fitted to
Dec 1–4 has no reason to repeat there.
