# BTC Ledger bot: early-leader commitment with a decisive-rotation rule.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON candle per line on stdin,
# quoted in BTC (prices are integer strings in pBTC, 10^-12 BTC, per whole
# unit), one JSON decision per line on stdout:
#   {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}
# with N a whole percent of total holdings between 20 and 100. An order
# decided on a candle fills at the open of that asset's next candle and pays
# a 0.3% fee. The run is scored on final BTC times (1 - worst drawdown) of
# the equity curve marked at each step's closes, so the design goal is to
# capture one real trend while never letting the curve sag.
#
# How it decides (see STRATEGY.md for the full statement):
#   - For the first WARM steps it only watches. Then it commits 100% to the
#     asset with the strongest momentum over the warm-up span, provided that
#     momentum clears a small quality bar; before the slow momentum exists
#     the trailing 48-step momentum takes over the leadership ranking.
#   - A held position is ridden through ordinary pullbacks. It is sold only
#     when the close falls TRAIL below the highest close since entry, when
#     the position's own trailing momentum breaks, or when, in the second
#     half of the window, another asset's 48-step momentum leads by a wide
#     ROTATE_EDGE (a decisive leadership change, at most once).
#   - If the equity curve ever falls DD_BRAKE below its peak, everything is
#     sold and the bot stays in BTC for the rest of the window.
#   - If no trade has filled by ELIG_STEP, the bot makes one small 20%
#     round trip in the flattest asset and closes it a few steps later, so
#     the entry always carries at least one filled trade at minimal cost.
#
# The bot receives no account feedback, so it keeps its own ledger view: it
# sees every candle and its own decisions, and replicates each fill at the
# next candle's open with the same integer arithmetic the harness uses
# (spend = floor(E * pct / 100) of total holdings E at decision time, sell
# amount from E and the latest close, proceeds and quantities floored with
# the 0.3% fee). A 100% sell is floored from equity, which can leave a few
# 10^-12 units of dust behind; positions worth under 0.1% of equity are
# therefore treated as flat. Orders on an asset whose next candle is not
# exactly one step later were rejected by the replay and are dropped.
#
# Pure standard library, no randomness, no clock: the same candles always
# produce the same decisions.

import json
import sys

STEP_MS = 15 * 60_000
ASSETS = ("ETH", "SOL", "RAY")
FEE_NUM, FEE_DEN = 9970, 10000  # 0.3% fee: keep 9970/10000 of every fill
START = 10 ** 12  # 1 BTC in pBTC

WARM = 24            # steps of observation before the first commitment
ENTRY_BAR = 0.008    # leader's warm-up momentum must clear +0.8%
TRAIL = 0.05         # trailing stop: 5% below the highest close since entry
ROTATE_FROM = 144    # rotations are considered only in the second half
ROTATE_EDGE = 0.05   # challenger must lead by 5 points of 48-step momentum
ROTATE_LOOK = 48     # leadership is ranked on 48-step (12 h) momentum
LAST_ENTRY = 240     # no fresh commitments after this step
ELIG_STEP = 208      # eligibility round trip starts no earlier than here
ELIG_HOLD = 4        # ... and is closed this many steps later
ELIG_STOP = 0.02     # ... or sooner if the asset slips 2% from entry
DD_BRAKE = 0.07      # flatten and stop if equity falls 7% from its peak

HOLD = {"action": "hold"}


def value(qty, price):
    """BTC value in pBTC of qty (10^-12 units) at price (pBTC per unit)."""
    return (qty * price) // 10 ** 12


class Ledger:
    """The bot's own view of its account, settled candle by candle."""

    def __init__(self):
        self.btc = START
        self.pos = {a: 0 for a in ASSETS}
        self.pending = {}        # asset -> (side, amount, decided t)
        self.latest_close = {}
        self.trades_filled = 0

    def settle(self, asset, t, open_):
        """Apply the pending order for asset if this candle is the next step.
        Returns the side that filled, or None when nothing filled."""
        order = self.pending.pop(asset, None)
        if order is None:
            return None
        side, amount, decided_t = order
        if t != decided_t + STEP_MS:
            return None  # no candle at the next step: the replay rejected it
        if side == "buy":
            if amount > self.btc:
                return None  # rejected: not enough BTC at the fill
            qty = ((amount * FEE_NUM // FEE_DEN) * 10 ** 12) // open_
            if qty == 0:
                return None  # rejected: quantity floored to zero
            self.btc -= amount
            self.pos[asset] += qty
            self.trades_filled += 1
            return "buy"
        qty = min(amount, self.pos[asset])
        if qty == 0:
            return None  # rejected: nothing left to sell
        self.btc += (value(qty, open_) * FEE_NUM) // FEE_DEN
        self.pos[asset] -= qty
        self.trades_filled += 1
        return "sell"

    def equity(self):
        e = self.btc
        for a, q in self.pos.items():
            if q and a in self.latest_close:
                e += value(q, self.latest_close[a])
        return e

    def holding(self, asset):
        """True when the position is worth more than sell dust (0.1%)."""
        q = self.pos[asset]
        if q == 0 or asset not in self.latest_close:
            return False
        return value(q, self.latest_close[asset]) * 1000 > self.equity()

    def buy(self, asset, t, pct):
        e = self.equity()
        spend = (e * pct) // 100
        if spend > self.btc:
            pct = (self.btc * 100) // e if e else 0
            if pct < 20:
                return None
            spend = (e * pct) // 100
        self.pending[asset] = ("buy", spend, t)
        return {"action": "buy", "pct": int(pct)}

    def sell_all(self, asset, t, close):
        e = self.equity()
        amount = ((e * 100 // 100) * 10 ** 12) // close
        self.pending[asset] = ("sell", amount, t)
        return {"action": "sell", "pct": 100}


class Bot:
    def __init__(self):
        self.ledger = Ledger()
        self.closes = {a: [] for a in ASSETS}
        self.cur_t = None
        self.step = -1
        self.eq_peak = START
        self.braked = False
        self.peak_close = {}     # asset -> highest close since entry
        self.rotations = 0
        self.elig = None         # (asset, entry step, entry close) once filled
        self.elig_done = False

    def momentum(self, asset, n):
        cs = self.closes[asset]
        if len(cs) <= n:
            return None
        return cs[-1] / cs[-1 - n] - 1.0

    def decide(self, asset, t, open_, close):
        led = self.ledger
        if self.cur_t is None or t != self.cur_t:
            self.cur_t = t
            self.step += 1
            e = led.equity()
            if e > self.eq_peak:
                self.eq_peak = e
            if self.eq_peak and e <= self.eq_peak * (1 - DD_BRAKE):
                self.braked = True
        filled = led.settle(asset, t, open_)
        if self.elig is not None and self.elig["asset"] == asset and self.elig["phase"] == "pending":
            if filled == "buy":
                # The eligibility buy filled at this candle's open: start its clock.
                self.elig = {"asset": asset, "phase": "open", "step": self.step, "price": open_}
                self.peak_close[asset] = close
            elif asset not in led.pending:
                self.elig = None  # the buy was rejected; allow a later retry
        led.latest_close[asset] = close
        self.closes[asset].append(close)
        if led.holding(asset):
            pc = self.peak_close.get(asset)
            if pc is None or close > pc:
                self.peak_close[asset] = close
        if asset in led.pending:
            return HOLD
        if led.holding(asset):
            return self._exit_rules(asset, t, close)
        return self._entry_rules(asset, t, close)

    def _exit_rules(self, asset, t, close):
        led = self.ledger
        if self.elig is not None and self.elig["asset"] == asset and self.elig["phase"] == "open":
            if self.step - self.elig["step"] >= ELIG_HOLD or close <= self.elig["price"] * (1 - ELIG_STOP):
                self.elig = None
                self.elig_done = True
                return led.sell_all(asset, t, close)
            return HOLD
        if self.braked:
            return led.sell_all(asset, t, close)
        pc = self.peak_close.get(asset)
        if pc is not None and close <= pc * (1 - TRAIL):
            return led.sell_all(asset, t, close)
        if self.step >= ROTATE_FROM and self.rotations < 1:
            mine = self.momentum(asset, ROTATE_LOOK)
            if mine is not None:
                for other in ASSETS:
                    if other == asset:
                        continue
                    m = self.momentum(other, ROTATE_LOOK)
                    if m is not None and m > mine + ROTATE_EDGE:
                        self.rotations += 1
                        return led.sell_all(asset, t, close)
        return HOLD

    def _entry_rules(self, asset, t, close):
        led = self.ledger
        if any(led.holding(a) for a in ASSETS) or led.pending:
            return HOLD
        # Eligibility round trip: one small trade if nothing has filled.
        if (not self.elig_done and led.trades_filled == 0 and self.elig is None
                and self.step >= ELIG_STEP):
            flat_asset, flat_move = None, None
            for a in ASSETS:
                m = self.momentum(a, 16)
                if m is None:
                    continue
                if flat_move is None or abs(m) < flat_move:
                    flat_asset, flat_move = a, abs(m)
            if flat_asset == asset:
                got = led.buy(asset, t, 20)
                if got is not None:
                    self.elig = {"asset": asset, "phase": "pending", "step": self.step, "price": close}
                    return got
            return HOLD
        # Commitment: back the momentum leader once it clears the bar.
        if self.braked or self.step < WARM or self.step > LAST_ENTRY:
            return HOLD
        look = WARM if (self.rotations == 0 and self.step <= WARM + 8) else ROTATE_LOOK
        mine = self.momentum(asset, look)
        if mine is None or mine < ENTRY_BAR:
            return HOLD
        for other in ASSETS:
            if other == asset:
                continue
            m = self.momentum(other, look)
            if m is not None and m > mine:
                return HOLD
        got = led.buy(asset, t, 100)
        if got is not None:
            self.peak_close[asset] = close
            return got
        return HOLD


def parse(line, bot):
    """One candle line -> one decision. Anything unreadable is a hold, so
    the bot stays in lockstep with the harness whatever arrives."""
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return HOLD
    if not isinstance(c, dict):
        return HOLD
    asset, t = c.get("asset"), c.get("t")
    open_, close = c.get("open"), c.get("close")
    if not isinstance(asset, str) or asset not in ASSETS or type(t) is not int:
        return HOLD
    for p in (open_, close):
        if not (isinstance(p, str) and p.isascii() and p.isdigit() and len(p) <= 20):
            return HOLD
    return bot.decide(asset, t, int(open_), int(close))


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(parse(line, bot), separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
