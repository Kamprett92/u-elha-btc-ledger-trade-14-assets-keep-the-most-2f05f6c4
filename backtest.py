#!/usr/bin/env python3
"""Dev-only backtest tool (not part of the bot): replays the practice dataset
through the bot as a subprocess and scores it with the competition's exact rules
(integer pBTC math, 0.3% fee, fills at the next open, final positions sold at the
latest close with fee). Mirrors the house ledger (sim/btc-ledger/ledger.ts).

Usage: python3 backtest.py <path-to-kit-dataset-dir> <bot command...>
Example: python3 backtest.py ../kit/dataset python3 -P -s main.py
"""
import gzip
import json
import subprocess
import sys

PBTC = 10 ** 12
START = PBTC
UNIVERSE = ("ETH", "SOL", "RAY")


def load_steps(dataset_dir):
    """BTC-quoted candles per step, in harness order (ETH, SOL, RAY)."""
    raw = {}
    for a in ("ETH", "SOL", "RAY", "BTC"):
        with gzip.open(f"{dataset_dir}/candles/{a}.ndjson.gz", "rt") as f:
            raw[a] = [json.loads(line) for line in f]
    steps = []
    for i in range(len(raw["BTC"])):
        step = []
        for a in UNIVERSE:
            ra, rb = raw[a][i], raw["BTC"][i]
            o = (int(ra["o"]) * PBTC) // int(rb["o"])
            c = (int(ra["c"]) * PBTC) // int(rb["c"])
            h = max(o, c, (int(ra["h"]) * PBTC) // int(rb["l"]))
            low = min(o, c, (int(ra["l"]) * PBTC) // int(rb["h"]))
            step.append({"asset": a, "t": ra["t"], "o": o, "h": h, "l": low, "c": c})
        steps.append(step)
    return steps


def line_of(c):
    return json.dumps({"asset": c["asset"], "t": c["t"], "open": str(c["o"]),
                       "high": str(c["h"]), "low": str(c["l"]), "close": str(c["c"]),
                       "volume": "0"}, separators=(",", ":"))


def parse_decision(text):
    try:
        x = json.loads(text)
    except Exception:
        return None
    if not isinstance(x, dict):
        return None
    keys = sorted(x.keys())
    if x.get("action") == "hold":
        return ("hold",) if keys == ["action"] else None
    if x.get("action") not in ("buy", "sell") or keys != ["action", "pct"]:
        return None
    p = x["pct"]
    if not isinstance(p, int) or isinstance(p, bool) or p < 20 or p > 100:
        return None
    return (x["action"], p)

def after_fee(x):
    return (x * 9970) // 10000


def replay(steps, decisions):
    """The replay: fills pending orders at each step's opens, then answers."""
    btc = START
    qty = {a: 0 for a in UNIVERSE}
    latest = {}
    pending = []  # (asset, side, amount, step): spend for a buy, qty for a sell
    curve = [START]
    trades = 0
    rejected = 0
    di = 0
    last = len(steps) - 1

    def equity():
        e = btc
        for a in UNIVERSE:
            if qty[a] > 0:
                e += (qty[a] * latest[a]) // PBTC
        return e

    for k, step in enumerate(steps):
        opens = {c["asset"]: c["o"] for c in step}
        for (asset, side, amount, _ds) in pending:
            op = opens.get(asset)
            if op is None:
                rejected += 1
                continue
            if side == "buy":
                q = (after_fee(amount) * PBTC) // op
                if q == 0:
                    rejected += 1
                    continue
                btc -= amount
                qty[asset] += q
                trades += 1
            else:
                btc += after_fee((amount * op) // PBTC)
                qty[asset] -= amount
                trades += 1
        pending = []
        for cd in step:
            latest[cd["asset"]] = cd["c"]
            d = parse_decision(decisions[di])
            di += 1
            if d is None or d[0] == "hold" or k == last:
                rejected += d is None or k == last and d[0] != "hold"
                continue
            want = (equity() * d[1]) // 100
            if d[0] == "buy":
                waiting = sum(p[2] for p in pending if p[1] == "buy")
                if want > btc - waiting:
                    rejected += 1
                    continue
                pending.append((cd["asset"], "buy", want, k))
            else:
                selling = sum(p[2] for p in pending
                              if p[1] == "sell" and p[0] == cd["asset"])
                left = qty[cd["asset"]] - selling
                if left <= 0:
                    rejected += 1
                    continue
                q = (want * PBTC) // cd["c"]
                if q == 0:
                    rejected += 1
                    continue
                pending.append((cd["asset"], "sell", min(q, left), k))
        curve.append(equity())
    rejected += len(pending)  # orders decided on the last step never fill
    for a in UNIVERSE:
        if qty[a]:
            btc += after_fee((qty[a] * latest[a]) // PBTC)
            qty[a] = 0
    curve.append(btc)
    peak = curve[0]
    num, den = 1, 1
    for e in curve:
        peak = max(peak, e)
        if e * den < num * peak:
            num, den = e, peak
    return {"final": curve[-1], "score": (curve[-1] * num) // den,
            "dd_ppm": ((den - num) * 1_000_000) // den,
            "trades": trades, "rejected": rejected}


def main():
    dataset_dir, cmd = sys.argv[1], sys.argv[2:]
    steps = load_steps(dataset_dir)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, bufsize=1)
    answers = []
    for step in steps:
        for cd in step:
            proc.stdin.write(line_of(cd) + "\n")
            proc.stdin.flush()
            answers.append(proc.stdout.readline().strip())
    proc.stdin.close()
    proc.wait(timeout=10)
    r = replay(steps, answers)
    print(f"lines={len(answers)} final={r['final'] / PBTC:.6f} BTC "
          f"score={r['score'] / PBTC:.6f} BTC ({r['score']} pBTC) "
          f"drawdown={r['dd_ppm'] / 10000:.4f}% ({r['dd_ppm']} ppm) "
          f"trades={r['trades']} rejected={r['rejected']}")


main()
