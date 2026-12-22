"""Hourly Solana trend bot for the make.fun solana-bars-1h replay.

Paper-trading only: this program speaks the agent-fun/bars-replay/v1 line
protocol on stdin/stdout and never touches a wallet, the network, the clock,
or the filesystem.  Two runs over the same bars produce identical replies.

Strategy (deterministic, long-only, no leverage):
  * Score every symbol by volatility-adjusted 18h momentum plus an
    EMA(6)/EMA(18) trend term.
  * Only enter when the cross-sectional median 18h return is positive
    (market regime filter), the symbol's own trend and momentum are
    positive, and its score clears a fixed threshold.  This keeps the bot
    mostly in cash during broad downtrends, where buy-and-hold bleeds.
  * Hold at most four positions, each capped at 24% of equity (under the
    25% house cap), with total exposure scaled by regime strength so a
    strong tape is ridden near-fully invested and a weak one lightly.
  * Exit slowly: only when the EMA trend breaks by a buffer after a
    minimum hold, or a volatility-scaled trailing stop (at least 4.5%
    below the peak close since entry) is hit.  Slow exits avoid the
    hourly whipsaw that fee-plus-slippage (about 15 bps a side) punishes.
  * A stopped-out symbol cools down for eight bars before re-entry.
  * If almost no trades have happened late in the window, small probe
    positions in the best-scoring symbols keep the entry inside the
    house minimum-trade guardrail without risking much capital.
"""

import json
import math
import sys

# --- strategy constants -----------------------------------------------------
LOOKBACK = 18          # momentum window, bars
EMA_FAST = 6
EMA_SLOW = 18
VOL_WINDOW = 24        # hourly log-return window for volatility
ENTRY_SCORE = 0.5      # minimum volatility-adjusted score to enter
MAX_POSITIONS = 4
MAX_WEIGHT = 0.24      # per-symbol cap, buffered under the 25% house cap
BASE_EXPOSURE = 0.80   # total exposure at a barely-positive regime
EXPOSURE_SLOPE = 14.0  # extra exposure per unit of median momentum
MAX_EXPOSURE = 0.96
EXIT_TREND_BUFFER = 0.005   # EMA trend must fall this far below zero to exit
MIN_HOLD = 4                # bars before a trend exit is allowed
STOP_FLOOR = 0.045          # trailing stop, at least this far below peak
STOP_VOL_MULT = 6.0         # ... or this many hourly volatilities
COOLDOWN = 8                # bars before a stopped symbol may re-enter
PROBE_AFTER_SEQ = 40        # late-window minimum-trade safeguard
PROBE_WEIGHT = 0.025
MAX_SLIPPAGE_BPS = 300      # bound vs latest close; impact here is tiny


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


class SymbolState:
    """Rolling history and indicators for one symbol."""

    __slots__ = ("closes", "ema_fast", "ema_slow", "log_returns",
                 "peak_since_entry", "entry_seq", "cooldown_until")

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.log_returns = []
        self.peak_since_entry = None
        self.entry_seq = None
        self.cooldown_until = -1

    def add_close(self, close):
        if self.closes:
            self.log_returns.append(math.log(close / self.closes[-1]))
            if len(self.log_returns) > VOL_WINDOW:
                self.log_returns.pop(0)
        self.closes.append(close)
        if len(self.closes) > LOOKBACK + 2:
            self.closes.pop(0)
        for attr, span in (("ema_fast", EMA_FAST), ("ema_slow", EMA_SLOW)):
            prev = getattr(self, attr)
            alpha = 2.0 / (span + 1)
            setattr(self, attr, close if prev is None
                    else alpha * close + (1.0 - alpha) * prev)
        if self.peak_since_entry is not None:
            self.peak_since_entry = max(self.peak_since_entry, close)

    @property
    def close(self):
        return self.closes[-1] if self.closes else None

    def volatility(self):
        rets = self.log_returns
        if len(rets) < 3:
            return 0.01
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return max(math.sqrt(var), 0.0005)

    def signal(self, seq):
        """(momentum, volatility, trend, score) or None with too little data."""
        bars_seen = seq + 1
        lookback = min(LOOKBACK, bars_seen - 1)
        if lookback < 4 or len(self.closes) <= lookback:
            return None
        momentum = self.closes[-1] / self.closes[-1 - lookback] - 1.0
        vol = self.volatility()
        trend = self.ema_fast / self.ema_slow - 1.0
        score = momentum / (vol * math.sqrt(lookback)) \
            + 0.1 * trend / vol
        return momentum, vol, trend, score


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.state = {s: SymbolState() for s in self.symbols}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}          # symbol -> qty (int, harness scale)
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.warmup_bars = int(hello.get("warmup_bars", 0))
        self.fills_seen = 0
        self.order_counter = 0

    def _client_id(self):
        self.order_counter += 1
        return "o%d" % self.order_counter

    def on_batch(self, batch):
        seq = int(batch["seq"])
        for bar in batch["bars"]:
            st = self.state.get(bar["symbol"])
            if st is not None:
                st.add_close(int(bar["c"]))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: int(p["qty"])
                          for p in account["positions"]}
        for fill in batch["fills"]:
            if fill["status"] == "filled":
                self.fills_seen += 1
        # Track entry peaks for symbols the harness says we now hold.
        for symbol in self.positions:
            st = self.state[symbol]
            if st.entry_seq is None:
                st.entry_seq = seq
                st.peak_since_entry = st.close
        for symbol, st in self.state.items():
            if symbol not in self.positions:
                st.entry_seq = None
                st.peak_since_entry = None
        if seq < self.warmup_bars:
            return []
        return self.decide(seq)

    def decide(self, seq):
        signals = {}
        for symbol in self.symbols:
            sig = self.state[symbol].signal(seq)
            if sig is not None:
                signals[symbol] = sig
        if not signals:
            return []
        orders = []
        selling = set()
        # --- exits first: trailing stop, then slow trend break ----------
        for symbol in sorted(self.positions):
            st = self.state[symbol]
            sig = signals.get(symbol)
            if sig is None or st.close is None:
                continue
            _momentum, vol, trend, _score = sig
            stop = max(STOP_FLOOR, STOP_VOL_MULT * vol)
            peak = st.peak_since_entry or st.close
            held = seq - (st.entry_seq if st.entry_seq is not None else seq)
            stopped = st.close / peak - 1.0 < -stop
            trend_exit = held >= MIN_HOLD and trend < -EXIT_TREND_BUFFER
            if stopped or trend_exit:
                orders.append({
                    "side": "sell",
                    "client_id": self._client_id(),
                    "symbol": symbol,
                    "qty": str(self.positions[symbol]),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                selling.add(symbol)
                st.cooldown_until = seq + COOLDOWN
        # --- entries: regime filter, then best scores --------------------
        regime = median([sig[0] for sig in signals.values()])
        held_after = len(self.positions) - len(selling)
        slots = MAX_POSITIONS - held_after
        if regime > 0 and slots > 0:
            candidates = [
                s for s in signals
                if s not in self.positions
                and self.state[s].cooldown_until <= seq
                and signals[s][3] > ENTRY_SCORE
                and signals[s][2] > 0
                and signals[s][0] > 0
            ]
            candidates.sort(key=lambda s: (-signals[s][3], s))
            exposure = min(MAX_EXPOSURE,
                           BASE_EXPOSURE + EXPOSURE_SLOPE * regime)
            for symbol in candidates[:slots]:
                weight = min(MAX_WEIGHT,
                             exposure / MAX_POSITIONS
                             * (1.0 + 0.15 * min(signals[symbol][3], 2.0)))
                orders.append(self._buy(symbol, weight))
        # --- minimum-trade safeguard: tiny late probes -------------------
        if (seq >= PROBE_AFTER_SEQ and self.fills_seen < 4
                and not self.positions and not orders):
            ranked = sorted(signals, key=lambda s: (-signals[s][3], s))
            for symbol in ranked[:MAX_POSITIONS]:
                orders.append(self._buy(symbol, PROBE_WEIGHT))
        return [o for o in orders if o is not None][:self.max_orders]

    def _buy(self, symbol, weight):
        notional = int(self.equity * weight)
        notional = min(notional, int(self.cash * 0.995))
        if notional < max(self.min_notional, 1):
            return None
        return {
            "side": "buy",
            "client_id": self._client_id(),
            "symbol": symbol,
            "notional_quote_units": str(notional),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(message)
            reply = {"type": "reply", "seq": int(message["seq"]),
                     "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
