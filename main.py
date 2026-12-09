#!/usr/bin/env python3
"""BTC Ledger bot (agent-fun/btc-ledger/v1): a deterministic trend-following bot trading
ETH, SOL and RAY against BTC on 15-minute candles.

Design in one paragraph: for each asset the bot keeps the history of closes in pBTC
(exact Python ints, never floats) and compares a fast moving average (last 8 closes,
2 hours) with a slow one (last 32 closes, 8 hours). It buys 30% of total holdings when
the fast average beats the slow average, the close is above the slow average, and
the 12-step (3-hour) momentum is not negative -- i.e. only into a confirmed uptrend
versus BTC. It exits the whole position when the fast average falls 1.50% below the
slow one, when the close falls 5% under the peak reached since entry (trailing stop),
or when the drawdown guard fires. The bands are deliberately asymmetric: entries are
eager (any fast-over-slow lead) because in a flat market the cost of waiting is
missing the rally when it finally comes, while exits demand a real reversal, because
15-minute closes are noisy and a bare moving-average cross fires on noise and burns
0.6% per round trip. A drawdown guard blocks new buys once equity is 3% under its
peak and exits every position once it is 5% under. At most one position per asset is
held, so at most ~90% of holdings is ever invested.

The bot tracks its own ledger exactly like the replay does, so it never issues a buy
it cannot afford or a sell of nothing held: a buy decided on a line fills at the next
candle's open (the next line for that asset closing exactly 15 minutes later); if the
next line is later, the order was rejected. Buys are sized off total holdings E (BTC
balance plus positions at latest closes) and capped by the BTC actually available
less the spend of buys still waiting to fill, with a small safety margin, so a buy
the replay would reject for insufficient BTC is never sent.

Fully deterministic: integer arithmetic only, fixed asset order, no randomness, no
clock, no I/O besides stdin/stdout. The same candles always give the same decisions.

Protocol: reads newline-delimited JSON candle lines from stdin, answers each with
exactly one JSON decision line on stdout before reading the next, exits on EOF.
Run as: python3 -P -s main.py
"""

import json
import sys

STEP_MS = 900_000            # 15 minutes, in ms
PBTC = 10 ** 12              # pBTC per BTC; also 10^-12 units per whole asset unit
START_PBTC = PBTC            # the bot starts with 1.0 BTC of paper money
FEE_NUM = 9970               # a trade keeps 99.70% after the 0.3% fee
FEE_DEN = 10_000

# --- Strategy parameters (round, robust; tuned only coarsely on the practice window) ---
FAST_N = 8                   # fast moving average: last 8 closes (2 hours)
SLOW_N = 32                  # slow moving average: last 32 closes (8 hours)
MOM_N = 12                   # momentum lookback: 12 closes (3 hours)
BUY_PCT = 30                 # buy this percent of total holdings per entry
MIN_PCT = 20                 # protocol minimum trade size
ENTRY_MOM_BP = 0             # buy only if 3h momentum is not negative (basis points)
TRAIL_KEEP_NUM = 95          # trailing stop: sell if close < 95% of peak since entry
BLOCK_DD_NUM = 97            # block new buys if equity < 97% of its peak
EXIT_DD_NUM = 95             # exit all positions if equity < 95% of its peak
COOLDOWN_STEPS = 4           # steps to wait before re-entering an asset just sold
ENTRY_BAND_BP = 0            # entry band: how far the fast average must beat the slow
                             # average to buy (0 = any lead; entries are cheap, exits
                             # are where the money is lost, so entries stay eager)
EXIT_BAND_BP = 150           # exit band: how far the fast average must fall below the
                             # slow average to sell (150bp = a real reversal, not noise)
BUY_MARGIN_NUM = 995         # buy spend must fit in 99.5% of available BTC (safety margin)
BUY_MARGIN_DEN = 1000

ASSETS = ("ETH", "SOL", "RAY")
HOLD = {"action": "hold"}


def after_fee(x):
    """What remains of x after the 0.3% fee, floored, exactly as the replay computes it."""
    return (x * FEE_NUM) // FEE_DEN


class AssetState:
    """Everything the bot remembers about one asset."""

    __slots__ = ("closes", "qty", "pending", "peak", "cooldown_until")

    def __init__(self):
        self.closes = []            # closes in pBTC, oldest first
        self.qty = 0                # units held, in 10^-12 units
        self.pending = None         # None, or (side, t_decided, amount):
                                    #   buy  -> amount is the spend in pBTC
                                    #   sell -> amount is the quantity to sell
        self.peak = 0               # highest close seen since the current entry
        self.cooldown_until = -1    # step index before which re-entry is barred


class Bot:
    """One bot instance: its ledger, its per-asset state, its decisions."""

    def __init__(self):
        self.btc = START_PBTC
        self.latest = {}            # asset -> latest close in pBTC
        self.assets = {a: AssetState() for a in ASSETS}
        self.equity_peak = START_PBTC
        self.step_idx = 0
        self.prev_t = None

    # --- ledger -------------------------------------------------------------
    def equity(self):
        """Total holdings E: BTC balance plus positions at latest closes, no fee."""
        e = self.btc
        for a in ASSETS:
            q = self.assets[a].qty
            if q > 0:
                e += (q * self.latest[a]) // PBTC
        return e

    def pending_buy_spend(self):
        """Spend of buys still waiting to fill (their BTC is reserved)."""
        s = 0
        for a in ASSETS:
            p = self.assets[a].pending
            if p is not None and p[0] == "buy":
                s += p[2]
        return s

    def apply_fill(self, asset, t, open_):
        """Settle the asset's pending order against this line: it filled at this
        candle's open only when this line closes exactly one step after the line
        the order was decided on; any later line means the order was rejected."""
        st = self.assets[asset]
        p = st.pending
        if p is None:
            return
        st.pending = None
        if t != p[1] + STEP_MS:
            return  # rejected (no candle at the next step): nothing changed
        if p[0] == "buy":
            spend = p[2]
            qty = (after_fee(spend) * PBTC) // open_
            if qty == 0:
                return  # rejected at the fill (zero quantity): no BTC taken
            self.btc -= spend
            st.qty += qty
            st.peak = self.latest[asset]
        else:
            qty = p[2]
            gross = (qty * open_) // PBTC
            self.btc += after_fee(gross)
            st.qty -= qty

    # --- signals (exact integer comparisons, no floats) ---------------------
    def averages(self, st):
        """(fast_sum, slow_sum): sums of the last FAST_N / SLOW_N closes.
        fast average > slow average  <=>  fast_sum * SLOW_N > slow_sum * FAST_N."""
        closes = st.closes
        return sum(closes[-FAST_N:]), sum(closes[-SLOW_N:])

    def momentum_bp(self, st):
        """3-hour momentum in basis points: (close - close 12 steps ago) / close12."""
        closes = st.closes
        now = closes[-1]
        then = closes[-1 - MOM_N]
        return ((now - then) * 10_000) // then

    # --- decisions ----------------------------------------------------------
    def decide(self, line):
        """The decision for one candle line. A line that cannot be read is answered
        hold, so the bot stays in lockstep whatever arrives."""
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t = c.get("asset"), c.get("t")
        open_, close = c.get("open"), c.get("close")
        if asset not in self.assets or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        o, k = int(open_), int(close)
        if o <= 0 or k <= 0:
            return HOLD

        st = self.assets[asset]
        if self.prev_t is None or t != self.prev_t:
            # A new step begins (lines arrive step by step, ETH, SOL, RAY).
            self.step_idx += 1 if self.prev_t is not None else 0
            self.prev_t = t
        self.latest[asset] = k
        self.apply_fill(asset, t, o)
        st.closes.append(k)

        # Equity, peak and drawdown guard, all on the bot's own ledger.
        e = self.equity()
        if e > self.equity_peak:
            self.equity_peak = e
        under_peak = (e * 100) // self.equity_peak  # percent of peak, floored
        block_buys = under_peak < BLOCK_DD_NUM
        exit_all = under_peak < EXIT_DD_NUM

        holding = st.qty > 0 or (st.pending is not None and st.pending[0] == "buy")
        if holding:
            if st.pending is not None:
                return HOLD  # an order is already waiting to fill: wait for it
            if st.qty > 0 and k > st.peak:
                st.peak = k
            # Exit when the uptrend breaks, the trailing stop trips, or the
            # drawdown guard fires.
            fast_sum, slow_sum = self.averages(st)
            trend_down = (fast_sum * SLOW_N * 10_000
                          < slow_sum * FAST_N * (10_000 - EXIT_BAND_BP))
            trail_hit = st.qty > 0 and k * 100 < st.peak * TRAIL_KEEP_NUM
            if exit_all or trend_down or trail_hit:
                want = e  # sell 100% of total holdings: the whole position
                qty = (want * PBTC) // k
                if qty <= 0:
                    return HOLD
                sell_qty = qty if qty < st.qty else st.qty
                st.pending = ("sell", t, sell_qty)
                st.cooldown_until = self.step_idx + COOLDOWN_STEPS
                st.peak = 0
                return {"action": "sell", "pct": 100}
            return HOLD

        # Flat in this asset: consider an entry.
        if st.pending is not None:
            return HOLD  # a sell is still waiting to fill
        if len(st.closes) < SLOW_N:
            return HOLD  # not enough history for the slow average yet
        if self.step_idx < st.cooldown_until:
            return HOLD
        if block_buys:
            return HOLD
        fast_sum, slow_sum = self.averages(st)
        if fast_sum * SLOW_N * 10_000 <= slow_sum * FAST_N * (10_000 + ENTRY_BAND_BP):
            return HOLD  # fast average not above slow by the entry band: no uptrend
        if k * SLOW_N <= slow_sum:
            return HOLD  # close not above the slow average
        if self.momentum_bp(st) < ENTRY_MOM_BP:
            return HOLD  # 3-hour momentum not positive
        # Size the buy off total holdings, capped by the BTC actually available.
        avail = self.btc - self.pending_buy_spend()
        max_spend = (avail * BUY_MARGIN_NUM) // BUY_MARGIN_DEN
        if max_spend <= 0:
            return HOLD
        pct = (max_spend * 100) // e
        if pct > BUY_PCT:
            pct = BUY_PCT
        if pct < MIN_PCT:
            return HOLD
        spend = (e * pct) // 100
        if spend > max_spend:
            return HOLD  # never send a buy the replay could reject
        st.pending = ("buy", t, spend)
        return {"action": "buy", "pct": pct}


def main():
    """Answer every line on stdin with one decision line on stdout, flushed at
    once, until end of input, then exit."""
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
