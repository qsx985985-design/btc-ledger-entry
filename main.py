# BTC Ledger bot: trend-following with drawdown control.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON line per 15-minute candle on
# stdin, quoted in BTC: {"asset":"ETH"|"SOL"|"RAY","t":<close ms>,
# "open":"...","high":"...","low":"...","close":"...","volume":"0"} with prices
# as decimal integer strings in pBTC per whole unit. Exactly one decision per
# line on stdout: {"action":"hold"} | {"action":"buy","pct":N} |
# {"action":"sell","pct":N}, N a whole number 20..100. Read until EOF, exit.
#
# Strategy (see STRATEGY.md): per asset, follow the trend with a fast/slow
# EMA crossover plus a momentum confirmation, scale in at most MAX_ENTRIES
# times, and exit fully on a reversal cross or a trailing stop. The bot keeps
# its own integer ledger mirroring the replay rules (fills at the next
# candle's open, 0.3% fee, floor divisions) so it knows its BTC balance,
# positions and total holdings E when it sizes orders. Fully deterministic:
# no randomness, no clock, no I/O besides stdin/stdout.

import json
import sys

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
START_PBTC = PBTC
FEE_NUM = 9970  # 0.3% fee: keep 9970/10000

# Strategy parameters (tuned on the practice window; see STRATEGY.md).
PARAMS = {
    "fast": 12,         # fast EMA length in candles (3 h)
    "slow": 32,         # slow EMA length in candles (8 h)
    "mom_lb": 8,        # momentum lookback in candles
    "mom_min": 0.012,   # min fractional gain over mom_lb to buy
    "stop": 0.05,       # trailing stop: exit if close falls this far below peak
    "buy_pct": 35,      # percent of total holdings per buy
    "no_entry_tail": 12,  # stop opening new positions this many steps before the end
    "total_steps": 288, # window length in steps
    "exit_mode": 1,     # exit on a fast-below-slow cross or the trailing stop
    "slow_rising": 0,   # 1: only buy while the slow EMA itself is rising
}


def set_params(p):
    PARAMS.update(p)


HOLD = {"action": "hold"}


class AssetState:
    __slots__ = ("closes", "qty", "pending", "peak", "ema_fast", "ema_slow", "ema_slow_prev")

    def __init__(self):
        self.closes = []        # float closes, oldest first
        self.qty = 0            # position in 1e-12 units
        self.pending = None     # (side, amount, t) decided last step, not yet filled
        self.peak = 0.0         # highest close since entry
        self.ema_fast = None
        self.ema_slow = None
        self.ema_slow_prev = None


class Bot:
    def __init__(self):
        self.btc = START_PBTC
        self.assets = {}
        self.latest = {}        # asset -> latest close (int pBTC)
        self.t0 = None
        self.step = -1

    def _asset(self, name):
        st = self.assets.get(name)
        if st is None:
            st = AssetState()
            self.assets[name] = st
        return st

    def _value(self, qty, price):
        return (qty * price) // PBTC

    def _after_fee(self, x):
        return (x * FEE_NUM) // 10000

    def equity(self):
        e = self.btc
        for name, st in self.assets.items():
            if st.qty > 0:
                e += self._value(st.qty, self.latest[name])
        return e

    def _apply_pending(self, st, t, open_price):
        """A pending order decided on the previous step fills at this candle's
        open when this line is exactly one step later; otherwise it was
        rejected (no candle at the next step) and nothing changed."""
        side, amount, pt = st.pending
        st.pending = None
        if t != pt + STEP_MS:
            return
        if side == "buy":
            q = (self._after_fee(amount) * PBTC) // open_price
            if q == 0:
                return  # zero_qty: rejected at the fill, takes no BTC
            self.btc -= amount
            st.qty += q
        else:
            gross = self._value(amount, open_price)
            self.btc += self._after_fee(gross)
            st.qty -= amount
            if st.qty <= 0:
                st.qty = 0
                st.peak = 0.0

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t, open_s, close_s = c.get("asset"), c.get("t"), c.get("open"), c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(open_s, str) and open_s.isascii() and open_s.isdigit()
                and isinstance(close_s, str) and close_s.isascii() and close_s.isdigit()):
            return HOLD
        if len(open_s) > 20 or len(close_s) > 20:
            return HOLD
        if self.t0 is None:
            self.t0 = t
        self.step = (t - self.t0) // STEP_MS
        open_price, close_price = int(open_s), int(close_s)
        st = self._asset(asset)
        if st.pending is not None:
            self._apply_pending(st, t, open_price)
        self.latest[asset] = close_price
        close_f = float(close_price)
        st.closes.append(close_f)
        p = PARAMS
        # Update EMAs.
        kf = 2.0 / (p["fast"] + 1)
        ks = 2.0 / (p["slow"] + 1)
        st.ema_fast = close_f if st.ema_fast is None else close_f * kf + st.ema_fast * (1 - kf)
        st.ema_slow_prev = st.ema_slow
        st.ema_slow = close_f if st.ema_slow is None else close_f * ks + st.ema_slow * (1 - ks)
        if st.qty > 0 and close_f > st.peak:
            st.peak = close_f
        # One order at a time per asset: while a fill is pending, hold.
        if st.pending is not None:
            return HOLD
        n = len(st.closes)
        if n < p["slow"] + 1:
            return HOLD
        fast, slow = st.ema_fast, st.ema_slow
        # --- Exit: holding and the trend reversed or the stop hit. ---
        if st.qty > 0:
            rev = (fast < slow) if p["exit_mode"] == 1 else \
                  (close_f < slow) if p["exit_mode"] == 2 else \
                  (fast < slow or close_f < slow)
            if rev or close_f < st.peak * (1 - p["stop"]):
                st.pending = ("sell", st.qty, t)
                return {"action": "sell", "pct": 100}
            return HOLD
        # --- Entry: confirmed uptrend only, and not in the final tail. ---
        if self.step >= p["total_steps"] - p["no_entry_tail"]:
            return HOLD
        if not (fast > slow and close_f > fast):
            return HOLD
        if p["slow_rising"] and st.ema_slow_prev is not None and slow <= st.ema_slow_prev:
            return HOLD
        if n > p["mom_lb"]:
            ref = st.closes[-1 - p["mom_lb"]]
            if close_f < ref * (1 + p["mom_min"]):
                return HOLD
        # Size the buy from our own ledger: spend = floor(E * pct / 100), and
        # never more than the BTC balance less other buys still waiting.
        e = self.equity()
        waiting = 0
        for other in self.assets.values():
            if other.pending is not None and other.pending[0] == "buy":
                waiting += other.pending[1]
        avail = self.btc - waiting
        pct = p["buy_pct"]
        spend = (e * pct) // 100
        if spend > avail:
            pct = (avail * 100) // e if e > 0 else 0
            if pct < 20:
                return HOLD
            spend = (e * pct) // 100
        st.pending = ("buy", spend, t)
        return {"action": "buy", "pct": pct}


def main():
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


if __name__ == "__main__":
    main()
