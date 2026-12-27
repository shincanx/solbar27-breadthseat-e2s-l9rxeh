#!/usr/bin/env python3
"""Breadth-Seat Dip: washout seats, bounce pyramid, staged exits.

A reactive seat bot for hourly Solana bars.  It does not chase strength:
a seat is only opened after breadth itself has washed out, meaning many
assets at once are down at least 3% over eight hours or at least 5% over
twenty-four hours.  That breadth arms the bot for ten bars.  Seats then
open either when the tape stabilises (the average two-hour return turns
positive while the eight-hour average is healing) or, while the slow
twenty-four-hour washout regime persists, on a fresh local dip in a
still-washed name.  Seat size is tiered by the peak breadth of the
washout: three washed assets earn an 18% seat, four earn 22%, and five
or more earn 24.5% of equity, under the 25% position cap.  At most four
seats are held, chosen as the weakest washed names among the
above-median-volatility half of the universe, because the sleepy names
rarely bounce hard enough to pay the fees.

Once seated, a position that bounces at least 1.5% while breadth is
improving may pyramid once, adding 5% of equity up to the 24.5% cap.
Exits are staged: a fifth of the seat is sold at +2.7% (enough to bank
the bounce without amputating the seat that is still working), all is
sold at +5%, a 2.5% trailing giveback from the peak protects a seat
that has already reached +2.7%, a -5.5% stop cuts a failed seat, and a
seat held twenty bars without progress is recycled so the capital can
take the next washout instead of ageing in a flat name.  A two-bar
cooldown after each exit keeps the bot from immediately re-buying the
name it just sold.  If the tape never washes out, a small pace seat in
the weakest name late in the window keeps the trade count honest.

The wire protocol is implemented here from scratch with the standard
library only: newline-delimited JSON on stdin (hello, batch, done) and
one reply line per batch on stdout, echoing the batch sequence number.
Prices, quantities and quote amounts arrive as integer strings at their
declared scales and are converted exactly once, at the boundary.
"""

import json
import statistics
import sys

MAX_SEATS = 4
SIZE_BY_BREADTH = {3: 18.0, 4: 22.0, 5: 24.5}
CAP_PCT = 24.5
ARM_BREADTH = 5
ARM_B24 = 4
ARM_WINDOW = 10
STAB_R2 = 0.3
REFILL_AVG_R24 = -3.5
CAND_R8 = 3.0
CAND_R24 = 4.0
CHASE_R4 = 2.5
REFILL_DIP_R4 = 0.8
W8 = 0.35
PYRAMID_TRIGGER = 1.5
PYRAMID_ADD_PCT = 5.0
TP1 = 2.7
TP1_FRAC = 0.20
TP2 = 5.0
TRAIL_ARM = 2.7
TRAIL = 2.5
STOP = 5.5
MAX_HOLD = 20
COOLDOWN = 2
MIN_BUY_USD = 50.0
MIN_ADD_USD = 100.0
MAX_SLIPPAGE_BPS = 500


class SeatBot:
    def __init__(self):
        self.symbols = []
        self.price_scale = {}
        self.qty_scale = {}
        self.quote_scale = 6
        self.warmup_bars = 0
        self.hist = {}
        self.index = -1
        self.arm_until = -1
        self.arm_peak = 0
        self.r8avg_hist = []
        self.state = {}
        self.pending_breadth = {}
        self.cooldown_until = {}
        self.fills_seen = 0
        self.order_seq = 0

    def on_hello(self, msg):
        self.symbols = [s["symbol"] for s in msg.get("symbols", [])]
        for s in msg.get("symbols", []):
            self.price_scale[s["symbol"]] = int(s["price_scale"])
            self.qty_scale[s["symbol"]] = int(s["qty_scale"])
            self.hist[s["symbol"]] = []
        capital = msg.get("capital", {})
        self.quote_scale = int(capital.get("quote_scale", 6))
        self.warmup_bars = int(msg.get("warmup_bars", 0) or 0)

    def ret(self, sym, lookback):
        h = self.hist.get(sym, [])
        if len(h) <= lookback or h[-1 - lookback] <= 0:
            return 0.0
        return (h[-1] / h[-1 - lookback] - 1.0) * 100.0

    def has(self, lookback):
        return bool(self.symbols) and len(self.hist[self.symbols[0]]) > lookback

    def next_id(self, sym):
        self.order_seq += 1
        return "seat-%d-%s" % (self.order_seq, sym.lower())

    def buy_order(self, sym, usd, breadth):
        self.pending_breadth[sym] = breadth
        units = int(usd * (10 ** self.quote_scale))
        return {
            "side": "buy",
            "client_id": self.next_id(sym),
            "symbol": sym,
            "notional_quote_units": str(max(units, 1)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def sell_order(self, sym, qty_units):
        return {
            "side": "sell",
            "client_id": self.next_id(sym),
            "symbol": sym,
            "qty": str(int(qty_units)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def on_batch(self, msg):
        self.index += 1
        i = self.index
        bars = {b["symbol"]: b for b in msg.get("bars", [])}
        for sym in self.symbols:
            bar = bars.get(sym)
            if bar is not None:
                close = int(bar["c"]) / (10 ** self.price_scale[sym])
                self.hist[sym].append(close)
            elif self.hist[sym]:
                self.hist[sym].append(self.hist[sym][-1])
        self.fills_seen += sum(
            1 for f in msg.get("fills", []) if f.get("status") == "filled"
        )
        account = msg.get("account", {})
        cash = int(account.get("cash_quote_units", "0")) / (10 ** self.quote_scale)
        equity = int(account.get("equity_quote_units", "0")) / (10 ** self.quote_scale)
        if equity <= 0:
            equity = max(cash, 1.0)
        positions = {}
        for p in account.get("positions", []):
            qty_units = int(p["qty"])
            if qty_units <= 0:
                continue
            sym = p["symbol"]
            qty = qty_units / (10 ** self.qty_scale[sym])
            cost = int(p["cost_quote_units"]) / (10 ** self.quote_scale)
            positions[sym] = {"qty": qty, "qty_units": qty_units, "cost": cost}
        for sym in list(self.state):
            if sym not in positions:
                del self.state[sym]
                self.cooldown_until[sym] = i + COOLDOWN
        for sym, pos in positions.items():
            if sym not in self.state:
                avg = pos["cost"] / pos["qty"] if pos["qty"] > 0 else 0.0
                self.state[sym] = {
                    "peak": avg,
                    "entry_index": i,
                    "stage": 0,
                    "added": False,
                    "breadth_in": self.pending_breadth.get(sym, 0),
                }
        orders = []
        if i < self.warmup_bars:
            return orders
        syms = self.symbols
        wash = [
            s
            for s in syms
            if (self.has(8) and self.ret(s, 8) <= -3.0)
            or (self.has(24) and self.ret(s, 24) <= -5.0)
        ]
        breadth = len(wash)
        b24 = sum(1 for s in syms if self.has(24) and self.ret(s, 24) <= -5.0)
        r8avg = sum(self.ret(s, 8) for s in syms) / len(syms) if self.has(8) else 0.0
        r2avg = sum(self.ret(s, 2) for s in syms) / len(syms) if self.has(2) else 0.0
        self.r8avg_hist.append(r8avg)
        if breadth >= ARM_BREADTH or b24 >= ARM_B24:
            if i > self.arm_until:
                self.arm_peak = breadth
            else:
                self.arm_peak = max(self.arm_peak, breadth)
            self.arm_until = i + ARM_WINDOW
        avail = cash
        exiting = set()
        elapsed = i - self.warmup_bars
        for sym in list(positions):
            pos = positions[sym]
            st = self.state[sym]
            close = self.hist[sym][-1]
            avg = pos["cost"] / pos["qty"] if pos["qty"] > 0 else close
            pnl = (close / avg - 1.0) * 100.0 if avg > 0 else 0.0
            st["peak"] = max(st["peak"], close)
            peak_pnl = (st["peak"] / avg - 1.0) * 100.0 if avg > 0 else 0.0
            giveback = (close / st["peak"] - 1.0) * 100.0 if st["peak"] > 0 else 0.0
            held = i - st["entry_index"]
            frac = 0.0
            if pnl <= -STOP:
                frac = 1.0
            elif st["stage"] == 0 and pnl >= TP1:
                frac = TP1_FRAC
                st["stage"] = 1
            elif pnl >= TP2:
                frac = 1.0
            elif peak_pnl >= TRAIL_ARM and giveback <= -TRAIL:
                frac = 1.0
            elif held >= MAX_HOLD and pnl >= 0.0:
                frac = 1.0
            elif held >= MAX_HOLD + 18:
                frac = 1.0
            elif self.fills_seen < 8 and elapsed >= 52 and held >= 3 and pnl >= -1.0:
                frac = 1.0
            if frac > 0:
                qty_units = pos["qty_units"] if frac >= 1.0 else int(pos["qty_units"] * frac)
                if qty_units > 0:
                    orders.append(self.sell_order(sym, qty_units))
                    if frac >= 1.0:
                        exiting.add(sym)
        for sym in list(positions):
            st = self.state[sym]
            if sym in exiting or st["added"] or st["stage"] > 0:
                continue
            pos = positions[sym]
            close = self.hist[sym][-1]
            avg = pos["cost"] / pos["qty"] if pos["qty"] > 0 else close
            pnl = (close / avg - 1.0) * 100.0 if avg > 0 else 0.0
            if pnl >= PYRAMID_TRIGGER and breadth < st["breadth_in"]:
                add = min(
                    equity * PYRAMID_ADD_PCT / 100.0,
                    equity * CAP_PCT / 100.0 - pos["qty"] * close,
                    avail * 0.95,
                )
                if add >= MIN_ADD_USD:
                    orders.append(self.buy_order(sym, add, breadth))
                    avail -= add
                    st["added"] = True
        seats = len([s for s in positions if s not in exiting])
        stab = r2avg >= STAB_R2 and (
            len(self.r8avg_hist) <= 2 or r8avg > self.r8avg_hist[-3]
        )
        refill = (
            seats < MAX_SEATS
            and self.has(24)
            and (breadth >= 2 or sum(self.ret(s, 24) for s in syms) / len(syms) <= REFILL_AVG_R24)
        )
        if ((i <= self.arm_until and stab) or refill) and seats < MAX_SEATS:
            peak = self.arm_peak if i <= self.arm_until else max(breadth, 3)
            size = SIZE_BY_BREADTH[min(max(peak, 3), 5)]
            vols = {}
            for sym in syms:
                h = self.hist[sym][-49:]
                rs = [(h[k] / h[k - 1] - 1.0) * 100.0 for k in range(1, len(h))]
                vols[sym] = statistics.pstdev(rs) if len(rs) > 4 else 0.0
            vol_sorted = sorted(vols.values())
            vol_med = vol_sorted[len(vol_sorted) // 2] if vol_sorted else 0.0
            cand = []
            for sym in syms:
                if vols[sym] < vol_med or sym in positions:
                    continue
                if self.cooldown_until.get(sym, -1) > i:
                    continue
                washed = (self.has(8) and self.ret(sym, 8) <= -CAND_R8) or (
                    self.has(24) and self.ret(sym, 24) <= -CAND_R24
                )
                if not washed or self.ret(sym, 4) > CHASE_R4:
                    continue
                if refill and not (i <= self.arm_until and stab):
                    if self.ret(sym, 4) > -REFILL_DIP_R4:
                        continue
                cand.append(sym)
            cand.sort(
                key=lambda s: W8 * self.ret(s, 8)
                + (1.0 - W8) * (self.ret(s, 24) if self.has(24) else self.ret(s, 8))
            )
            for sym in cand[: MAX_SEATS - seats]:
                notional = min(equity * size / 100.0, avail * 0.97)
                if notional >= MIN_BUY_USD:
                    orders.append(self.buy_order(sym, notional, peak))
                    avail -= notional
        if not orders and not positions and elapsed >= 40 and self.fills_seen < 8:
            weakest = sorted(syms, key=lambda s: self.ret(s, 24))[0]
            if self.cooldown_until.get(weakest, -1) <= i and self.ret(weakest, 24) <= -2.0:
                notional = min(equity * 0.10, cash * 0.9)
                if notional >= MIN_BUY_USD:
                    orders.append(self.buy_order(weakest, notional, breadth))
        return orders


def main():
    bot = SeatBot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": msg.get("seq", 0), "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
