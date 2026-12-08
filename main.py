#!/usr/bin/env python3
"""BTC Ledger bot: mean-reversion swing trader on ETH/SOL/RAY quoted in BTC.

Protocol (agent-fun/btc-ledger/v1): one JSON candle line in per line on stdin,
exactly one decision line out per line on stdout, then exit at EOF.
Prices are exact integer strings in pBTC per whole unit; volume is always "0".

Strategy (see STRATEGY.md for the full write-up):
  * Mean reversion at the 15-minute scale: 15-minute returns on these pairs show
    slightly negative lag-1 autocorrelation on the practice window, so the bot
    buys dips below a medium-term average and sells rips above it, instead of
    chasing momentum.
  * Per asset it tracks its own positions by mirroring the replay's fill rules
    exactly (an order decided on a line fills at the open of the asset's next
    candle, 15 minutes later), so it always knows its BTC balance, its holdings
    and its total equity, and can enforce a hard drawdown guard.
  * Entry: buy 20% of total holdings when the close is far enough below its
    N-step moving average AND the short-term dip is deep enough.
  * Exit: sell 100% when the close recovers above its moving average, when the
    position has gained its target, on a stop-loss below the entry, on a
    trailing give-back from the position's peak, or after a maximum hold.
  * Drawdown guard: if mirrored equity falls more than MAX_DD below its peak,
    liquidate every position and pause new entries for a cooldown.
  * No new entries in the last BUY_CUTOFF steps, so late buys still have time
    to exit before the forced closing sale.

Deterministic: no randomness, no time, no network, no floats in any decision
that could vary run to run (floats are used only for fixed log-ratio thresholds
computed from the same integer inputs in the same order, which is deterministic
in CPython). Two runs on the same candles give byte-identical output.
"""

import json
import math
import sys

# ---------------------------------------------------------------- parameters
# Moving-average window (steps of 15 min) for the mean-reversion reference.
MA_N = 24            # 6 hours
# Entry: close must be at least this far below its MA (log ratio) ...
ENTRY_Z = 0.010      # -1.0%
# ... and the last DIP_N steps must have fallen at least this far.
DIP_N = 4
DIP_MIN = 0.008      # -0.8% over the last 4 closes
# Exit: sell when the close recovers to this far above its MA ...
EXIT_Z = 0.004       # +0.4%
# ... or the position gains this much from its fill price ...
PROFIT_TARGET = 0.025  # +2.5%
# ... or it loses this much from its fill price (stop-loss) ...
STOP_LOSS = 0.012    # -1.2%
# ... or it gives back this much from its best close since entry (trailing).
TRAIL_GIVEBACK = 0.010  # -1.0%
# Maximum hold of one position, in steps (15 min each).
MAX_HOLD = 96       # 24 hours
# Buy size, percent of total holdings (minimum allowed is 20).
BUY_PCT = 50
# Strategy mode: "meanrev" (buy dips / sell rips), "trend" (slow MA crossover),
# "breakout" (buy new N-step highs), "buyhold" (buy once, hold to the end).
MODE = "meanrev"
MA_FAST = 12           # fast MA window for trend filter (steps)
MA_SLOW = 48           # slow MA window for trend filter (steps)
BREAK_N = 24           # lookback for breakout mode (steps)
# Trend filter for dip entries: only full size while the 12-step MA is above
# the 48-step MA; "hard" blocks the entry outright while it fails.
TREND_FILTER = True
FILTER_MODE = "hard"
# Drawdown guard: liquidate all and pause entries while equity is more than
# this far below its peak.
MAX_DD = 0.010       # -1.0%
COOLDOWN = 8         # steps to wait after the guard fires
# No new buys in the last this many steps of the window.
BUY_CUTOFF = 16      # steps
# ---------------------------------------------------------------- constants
PBTC = 10 ** 12
START_PBTC = PBTC
STEP_MS = 15 * 60_000
FEE_NUM = 9970       # 0.3% fee: keep 9970/10000
FEE_DEN = 10_000
HOLD = '{"action":"hold"}'

UNIVERSE = ("ETH", "SOL", "RAY")


def after_fee(x):
    return (x * FEE_NUM) // FEE_DEN


def value(q, p):
    return (q * p) // PBTC


class AssetState:
    __slots__ = ("closes", "qty", "entry_price", "entry_step", "peak_close",
                 "pending", "latest")

    def __init__(self):
        self.closes = []        # close prices (int pBTC), oldest first
        self.qty = 0            # units held, in 10^-12 units
        self.entry_price = 0    # fill open of the current position
        self.entry_step = -1
        self.peak_close = 0     # best close since entry (trailing stop)
        self.pending = None     # (side, t_decided, amount, step) or None
        self.latest = 0         # latest close seen


class Bot:
    def __init__(self, params=None):
        p = params or {}
        self.ma_n = p.get("ma_n", MA_N)
        self.entry_z = p.get("entry_z", ENTRY_Z)
        self.dip_n = p.get("dip_n", DIP_N)
        self.dip_min = p.get("dip_min", DIP_MIN)
        self.exit_z = p.get("exit_z", EXIT_Z)
        self.profit_target = p.get("profit_target", PROFIT_TARGET)
        self.stop_loss = p.get("stop_loss", STOP_LOSS)
        self.trail = p.get("trail", TRAIL_GIVEBACK)
        self.max_hold = p.get("max_hold", MAX_HOLD)
        self.buy_pct = p.get("buy_pct", BUY_PCT)
        self.mode = p.get("mode", MODE)
        self.ma_fast = p.get("ma_fast", MA_FAST)
        self.ma_slow = p.get("ma_slow", MA_SLOW)
        self.break_n = p.get("break_n", BREAK_N)
        self.trend_filter = p.get("trend_filter", TREND_FILTER)
        # "hard": block dip-buys while the trend filter fails.
        # "size": allow them at minimum size (20%) instead.
        self.filter_mode = p.get("filter_mode", FILTER_MODE)
        self.max_dd = p.get("max_dd", MAX_DD)
        self.cooldown = p.get("cooldown", COOLDOWN)
        self.buy_cutoff = p.get("buy_cutoff", BUY_CUTOFF)
        self.btc = START_PBTC
        self.assets = {a: AssetState() for a in UNIVERSE}
        self.peak_equity = START_PBTC
        self.cooldown_until = -1
        self.step = -1          # current step index (counted from lines seen)
        self._last_t = None
        self.fills = 0          # filled orders so far (insurance bookkeeping)

    # -- mirrored ledger -------------------------------------------------
    def equity(self):
        e = self.btc
        for a in UNIVERSE:
            st = self.assets[a]
            if st.qty > 0:
                e += value(st.qty, st.latest)
        return e

    def _resolve_pending(self, st, t, open_):
        """Apply or reject the pending order for this asset at this line.

        The replay fills an order at the open of the asset's next candle, i.e.
        the line closing exactly 15 minutes after the line it was decided on.
        A later line means the asset had no candle at the next step: rejected.
        """
        if st.pending is None:
            return
        side, t_dec, amount, _step = st.pending
        if t == t_dec + STEP_MS:
            if side == "buy":
                q = (after_fee(amount) * PBTC) // open_
                if q > 0:
                    self.btc -= amount
                    st.qty += q
                    st.entry_price = open_
                    st.entry_step = self.step
                    st.peak_close = open_
                    self.fills += 1
            else:  # sell
                gross = value(amount, open_)
                self.btc += after_fee(gross)
                st.qty -= amount
                if st.qty == 0:
                    st.entry_price = 0
                self.fills += 1
        # else: no candle at the next step -> rejected, nothing changes.
        st.pending = None

    # -- decision --------------------------------------------------------
    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        open_ = c.get("open")
        close = c.get("close")
        if asset not in self.assets or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        o = int(open_)
        k = int(close)
        if o <= 0 or k <= 0:
            return HOLD

        # Step counter: lines arrive in step order; a new step starts when the
        # timestamp jumps (first line of a step has a new t).
        if self._last_t is None or t != self._last_t:
            if self._last_t is not None and t > self._last_t:
                self.step += 1
            elif self._last_t is None:
                self.step = 0
            self._last_t = t

        st = self.assets[asset]
        self._resolve_pending(st, t, o)
        st.latest = k
        st.closes.append(k)
        if st.qty > 0 and k > st.peak_close:
            st.peak_close = k

        # Never decide while an order for this asset is still waiting to fill:
        # a second order would stack on the same fill and is never needed.
        if st.pending is not None:
            return HOLD

        eq = self.equity()
        if eq > self.peak_equity:
            self.peak_equity = eq

        # ---- drawdown guard: liquidate everything, then pause entries.
        guard = eq < self.peak_equity * (1.0 - self.max_dd)
        if guard:
            self.cooldown_until = self.step + self.cooldown
            if st.qty > 0:
                return self._sell(st, eq, 100)
            return HOLD
        in_cooldown = self.step <= self.cooldown_until

        # ---- exit a held position.
        if st.qty > 0:
            if self._should_exit(st, k):
                return self._sell(st, eq, 100)
            return HOLD

        # ---- enter a new position.
        if in_cooldown:
            return HOLD
        if self.step >= 288 - self.buy_cutoff:
            return HOLD
        pct = self._enter_pct(st, k)
        if pct:
            return self._buy(st, eq, pct)
        return HOLD

    def _should_exit(self, st, k):
        # Stop-loss from the fill price.
        if k <= st.entry_price * (1.0 - self.stop_loss):
            return True
        # Trailing give-back from the position's best close.
        if k <= st.peak_close * (1.0 - self.trail):
            return True
        # Maximum hold.
        if self.step - st.entry_step >= self.max_hold:
            return True
        if self.mode == "meanrev":
            # Profit target from the fill price.
            if k >= st.entry_price * (1.0 + self.profit_target):
                return True
            # Mean reversion complete: recovered above the moving average.
            ma = self._ma(st)
            if ma is not None and k >= ma * (1.0 + self.exit_z):
                return True
        elif self.mode == "trend":
            fast = self._ma_n(st, self.ma_fast)
            slow = self._ma_n(st, self.ma_slow)
            if fast is not None and slow is not None and fast < slow:
                return True
            if slow is not None and k < slow:
                return True
        elif self.mode == "breakout":
            closes = st.closes[:-1]
            if len(closes) >= self.break_n and k < min(closes[-self.break_n:]):
                return True
        elif self.mode == "buyhold":
            return False
        elif self.mode in ("hybrid", "dip-ride"):
            # Profit target from the fill price.
            if k >= st.entry_price * (1.0 + self.profit_target):
                return True
            # Regime break: close decisively below the long moving average.
            slow = self._ma_n(st, self.ma_slow)
            if slow is not None and k < slow * (1.0 - self.exit_z):
                return True
        return False

    def _enter_pct(self, st, k):
        """Buy size for this line: 0 = no entry.

        Mean-reversion modes: a dip signal always qualifies, but the size
        depends on the trend filter: full size when the medium-term trend is
        up (fast MA above slow MA), minimum size when it is not. That keeps
        some upside capture in uptrends while limiting how much a falling
        knife can cost. Other modes buy a fixed size on their own signal.
        """
        if self.mode in ("meanrev", "hybrid", "dip-ride"):
            if self.mode == "hybrid" and not self._dip_signal(st, k):
                slow = self._ma_n(st, self.ma_slow)
                fast = self._ma_n(st, self.ma_fast)
                if (slow is not None and fast is not None and fast > slow
                        and k > slow * (1.0 + self.entry_z)):
                    return self.buy_pct
                return 0
            if not self._dip_signal(st, k):
                return 0
            if not self.trend_filter:
                return self.buy_pct
            fast = self._ma_n(st, self.ma_fast)
            slow = self._ma_n(st, self.ma_slow)
            if fast is not None and slow is not None and fast >= slow:
                return self.buy_pct
            if self.filter_mode == "hard":
                # Insurance: an entry with no filled trade at all ranks below
                # every entry that traded and takes no prize, however good its
                # score. If nothing has filled by step 250, take the next dip
                # at minimum size even with the trend filter failing.
                if self.step >= 250 and self.fills == 0:
                    return 20
                return 0
            return 20
        if self._should_enter(st, k):
            return self.buy_pct
        return 0

    def _should_enter(self, st, k):
        if self.mode == "buyhold":
            return self.step >= 0
        if self.mode == "trend":
            fast = self._ma_n(st, self.ma_fast)
            slow = self._ma_n(st, self.ma_slow)
            if fast is None or slow is None:
                return False
            return fast > slow and k > slow
        if self.mode == "breakout":
            closes = st.closes[:-1]
            if len(closes) < self.break_n:
                return False
            return k > max(closes[-self.break_n:])
        if self.mode in ("hybrid", "dip-ride"):
            # Dip entry (same as meanrev) ...
            if self._dip_signal(st, k):
                return True
            if self.mode == "hybrid":
                # ... or trend entry: decisively above the long average.
                slow = self._ma_n(st, self.ma_slow)
                if slow is not None and k > slow * (1.0 + self.entry_z):
                    fast = self._ma_n(st, self.ma_fast)
                    if fast is not None and fast > slow:
                        return True
            return False
        # meanrev (default)
        return self._dip_signal(st, k)

    def _dip_signal(self, st, k):
        """Mean-reversion dip: close far below its MA and a real short dip."""
        ma = self._ma(st)
        if ma is None:
            return False
        if k > ma * (1.0 - self.entry_z):
            return False
        closes = st.closes
        if len(closes) <= self.dip_n:
            return False
        if k > closes[-1 - self.dip_n] * (1.0 - self.dip_min):
            return False
        return True

    def _ma(self, st):
        return self._ma_n(st, self.ma_n)

    def _ma_n(self, st, n):
        closes = st.closes
        if len(closes) < n:
            return None
        return sum(closes[-n:]) / n

    def _buy(self, st, eq, pct):
        spend = (eq * pct) // 100
        waiting = 0
        for a in UNIVERSE:
            p = self.assets[a].pending
            if p is not None and p[0] == "buy":
                waiting += p[2]
        if spend > self.btc - waiting:
            return HOLD
        st.pending = ("buy", self._last_t, spend, self.step)
        return '{"action":"buy","pct":%d}' % pct

    def _sell(self, st, eq, pct):
        want = (eq * pct) // 100
        q = (want * PBTC) // st.latest
        if q <= 0 or st.qty <= 0:
            return HOLD
        q = min(q, st.qty)
        st.pending = ("sell", self._last_t, q, self.step)
        return '{"action":"sell","pct":%d}' % pct


def main():
    bot = Bot()
    out = sys.stdout
    src = sys.stdin.buffer
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(bot.decide(line) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
