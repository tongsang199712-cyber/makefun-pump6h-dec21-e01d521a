"""Pump.fun 6H Paper Sprint bot (agent-fun/replay/v2, Python).

Strategy: selective early-momentum entries with wide, noise-tolerant exits.

Pump.fun bonding curves are extremely noisy at trade granularity: tight
stop-losses get chopped out by ordinary two-way flow, while the coins that
pay are the minority that keep climbing toward completion. So this bot:

* Enters only young curves (first minutes after creation) whose recent tape
  shows real demand: net SOL inflow over the last trades, several distinct
  buyers, the creator NOT being a large buyer of its own coin (a strong
  negative tell in the dev data), and enough real SOL in the curve that the
  position is meaningful but not already crowded out.
* Sizes every entry small and flat (no pyramiding into a falling knife, no
  averaging down), respecting the 1%-of-real-reserve order cap and keeping
  total exposure well under the 10 SOL paper capital, which bounds the
  maximum drawdown far below the 50% guardrail.
* Exits with a wide disaster stop, laddered take-profits (bank part at the
  first multiple, part at the second), a wide trailing stop once a position
  is meaningfully in profit, and a long time stop. Curve completion is
  closed by the replay itself.
* Guardrail pacing: the run needs round trips of at least 0.01 SOL on at
  least 20 coins. Main entries normally cover that; if the bot's own coin
  count lags a time-based pace, it opens tiny probe round trips (buy a
  liquid curve, sell it as soon as the buy lands) until back on pace.

Deterministic: no clock reads (time comes from event timestamps), no
randomness, iteration only over insertion-ordered dicts fed by the batch
stream. All state derives from the harness messages.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters -----------------------------------------------------------
WIN_TRADES = 10          # tape window (trades) for the entry signal
MIN_NET_SOL = 5.0        # net inflow (buys - sells) over the window
MIN_BUYERS = 6           # distinct buyers in the window
MAX_BUYER_SHARE = 0.5    # largest single buyer's share of window buy SOL
ACCEL = 1.5              # newer-half net inflow >= ACCEL * older-half's
NEAR_HIGH = 0.0          # price now >= NEAR_HIGH * window high (0 = off)
MAX_CREATOR_BUY_SOL = 0.5  # creator's own buys so far must stay under this
MIN_RQ_SOL = 3.0         # real SOL reserve bounds at entry
MAX_RQ_SOL = 30.0
MIN_UP = 0.0             # price move across the window (fraction)
MAX_UP = 1.0
ENTRY_AGE_MIN = 300      # slots since creation; skip the bundled-launch dump
ENTRY_AGE_MAX = 3000     # slots since creation; only young curves
MIN_TRADES = 10          # trades seen before entry is considered

# --- sizing / exits ----------------------------------------------------------
STAKE_SOL = 0.06
MIN_BUY_SOL = 0.01
BUY_SLIP_BPS = 2500
STOP = 0.40              # sell whole when close value <= cost * (1 - STOP)
TP1 = 1.6                # first ladder rung (value / cost)
TP1_FRAC = 0.7           # fraction of the position sold at TP1
TP2 = 5.0                # second ladder rung
TP2_FRAC = 0.5           # fraction of the remainder sold at TP2
TRAIL = 0.50             # trailing stop from peak close value
TRAIL_ARM = 0.50         # arms once value >= cost * (1 + TRAIL_ARM)
MAX_HOLD_SLOTS = 1200
COOLDOWN_SLOTS = 500
MAX_ENTRIES = 1
MAX_EXPOSURE_SOL = 3.0   # total cost of open main positions
ADD_SOL = 0.06           # one add-on buy into a winning position
ADD_AT_MULT = 1.25       # add only once close value >= cost * ADD_AT_MULT
ADD_MAX_COST_SOL = 0.18  # stop adding past this total cost

# --- guardrail pacing ---------------------------------------------------------
TARGET_COINS = 26
PACE_SECS = 5 * 3600     # reach TARGET_COINS by this much event time
PROBE_SOL = 0.02
MAX_PROBES = 1

CURVE_FEE = 0.0125       # protocol 95bps + creator 30bps fallback


class Tape:
    __slots__ = ("created", "creator", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None
        self.creator = None
        self.trades = []          # (slot, is_buy, sol, user, price)
        self.entries = 0
        self.last_exit = -10**12


class Held:
    __slots__ = ("opened_slot", "peak_value", "stage", "exiting", "filled", "added")

    def __init__(self, slot):
        self.opened_slot = slot
        self.peak_value = 0.0
        self.stage = 0
        self.exiting = False
        self.filled = False
        self.added = False


tapes = {}
held = {}
probes = {}               # mint -> True once its buy filled (sell next)
my_coins = set()
first_ts = None
last_ts = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def price_of(curve):
    vt = curve.virtual_token_reserves
    if vt <= 0:
        return 0.0
    return curve.virtual_quote_reserves / vt


def close_value_sol(state, mint):
    """SOL the whole position would return if sold now (curve fee deducted)."""
    curve = state.curves.get(mint)
    pos = state.positions.get(mint)
    if curve is None or pos is None or pos.token_amount <= 0:
        return 0.0
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    if vt <= 0 or vq <= 0:
        return 0.0
    gross = (vq / LAMPORTS) * pos.token_amount / (vt + pos.token_amount)
    return gross * (1.0 - CURVE_FEE)


def entry_ok(state, mint, t, now):
    curve = state.curves.get(mint)
    if curve is None or curve.complete:
        return False
    if t.created is None or now - t.created > ENTRY_AGE_MAX:
        return False
    if now - t.created < ENTRY_AGE_MIN:
        return False
    if t.entries >= MAX_ENTRIES or now - t.last_exit <= COOLDOWN_SLOTS:
        return False
    if len(t.trades) < MIN_TRADES:
        return False
    rq = curve.real_quote_reserves / LAMPORTS
    if rq < MIN_RQ_SOL or rq > MAX_RQ_SOL:
        return False
    w = t.trades[-WIN_TRADES:]
    net = 0.0
    buy_sol = 0.0
    buyers = set()
    by_user = {}
    net_old = 0.0
    net_new = 0.0
    half = len(w) // 2
    for i, (_, is_buy, sol, user, _) in enumerate(w):
        signed = sol if is_buy else -sol
        net += signed
        if i < half:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buyers.add(user)
            by_user[user] = by_user.get(user, 0.0) + sol
    if net < MIN_NET_SOL or len(buyers) < MIN_BUYERS:
        return False
    if by_user and max(by_user.values()) > MAX_BUYER_SHARE * max(buy_sol, 1e-9):
        return False
    if ACCEL > 0 and net_new < ACCEL * max(net_old, 0.0):
        return False
    if t.creator is not None:
        cbuy = 0.0
        for _, is_buy, sol, user, _ in t.trades:
            if is_buy and user == t.creator:
                cbuy += sol
        if cbuy > MAX_CREATOR_BUY_SOL:
            return False
    p_start = w[0][4]
    p_now = price_of(curve)
    if p_start <= 0 or p_now <= 0:
        return False
    up = p_now / p_start - 1.0
    if up < MIN_UP or up > MAX_UP:
        return False
    if NEAR_HIGH > 0:
        high = max(tr[4] for tr in w)
        if high > 0 and p_now < NEAR_HIGH * high:
            return False
    return True


def on_batch(state, batch):
    global first_ts, last_ts
    now = batch["slot"]
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    orders = []

    # --- ingest fills: track our coins, probe progress, position fills
    for f in batch["fills"]:
        if f["status"] != "filled" or f["client_id"].startswith("_"):
            continue
        mint = f["mint"]
        my_coins.add(mint)
        if mint in probes and f["side"] == "buy":
            probes[mint] = True
        if mint in held and f["side"] == "buy":
            held[mint].filled = True

    # --- ingest events into tapes
    for e in batch["events"]:
        kind = e["event"]
        mint = e["mint"]
        t = tape_of(mint)
        if kind == "CreateEvent":
            t.created = e["slot"]
            t.creator = e.get("creator")
            ts = e.get("block_time")
            if ts is not None:
                if first_ts is None:
                    first_ts = ts
                last_ts = ts
        elif kind == "TradeEvent":
            sol = int(e["sol_amount"]) / LAMPORTS
            vt = int(e["virtual_token_reserves"])
            ev_price = int(e["virtual_quote_reserves"]) / vt if vt > 0 else 0.0
            t.trades.append((e["slot"], bool(e["is_buy"]), sol, e["user"],
                             ev_price))
            if len(t.trades) > 400:
                del t.trades[:200]
            if t.creator is None:
                t.creator = e.get("creator")
            ts = e.get("block_time")
            if ts is not None:
                if first_ts is None:
                    first_ts = ts
                last_ts = ts

    max_orders = caps["max_orders_per_batch"]

    # --- exits first
    for mint in list(held.keys()):
        h = held[mint]
        pos = state.positions.get(mint)
        if pos is None:
            if h.filled:
                tape_of(mint).last_exit = now
                del held[mint]
            continue
        if h.exiting:
            continue
        if any(p.order["side"] == "sell" and p.order["mint"] == mint
               for p in state.pending.values()):
            continue
        cost = pos.cost_lamports / LAMPORTS
        if cost <= 0:
            continue
        value = close_value_sol(state, mint)
        if value > h.peak_value:
            h.peak_value = value
        mult = value / cost
        sell_frac = 0.0
        if mult <= 1.0 - STOP:
            sell_frac = 1.0
        elif h.stage == 0 and mult >= TP1:
            sell_frac = TP1_FRAC
            h.stage = 1
        elif h.stage == 1 and mult >= TP2:
            sell_frac = TP2_FRAC
            h.stage = 2
        elif (h.peak_value >= cost * (1.0 + TRAIL_ARM)
              and value <= h.peak_value * (1.0 - TRAIL)):
            sell_frac = 1.0
        elif now - h.opened_slot > MAX_HOLD_SLOTS:
            sell_frac = 1.0
        if sell_frac > 0 and len(orders) < max_orders:
            amount = int(pos.token_amount * sell_frac)
            if amount <= 0:
                amount = pos.token_amount
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": amount, "max_slippage_bps": 10000})
            if sell_frac >= 0.999:
                h.exiting = True
        elif (not h.added and h.stage == 0 and mult >= ADD_AT_MULT
              and cost < ADD_MAX_COST_SOL and len(orders) < max_orders
              and not any(p.order["side"] == "buy" and p.order["mint"] == mint
                          for p in state.pending.values())):
            # Pyramid once into strength: the position is winning and the
            # curve still has room under the order cap.
            cap = state.max_buy_lamports(mint)
            amount = min(cap, int(ADD_SOL * LAMPORTS))
            if amount >= int(MIN_BUY_SOL * LAMPORTS) and state.free_cash_lamports() >= amount + tx:
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": amount,
                               "max_slippage_bps": BUY_SLIP_BPS})
                h.added = True

    # --- probe sells (buy landed -> sell it straight back)
    for mint in list(probes.keys()):
        if not probes[mint]:
            continue
        pos = state.positions.get(mint)
        if pos is None:
            del probes[mint]
            tape_of(mint).last_exit = now
            continue
        if any(p.order["side"] == "sell" and p.order["mint"] == mint
               for p in state.pending.values()):
            continue
        if len(orders) < max_orders:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount,
                           "max_slippage_bps": 10000})

    # --- entries
    free = state.free_cash_lamports()
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    exposure = 0.0
    for mint in held:
        pos = state.positions.get(mint)
        if pos is not None:
            exposure += pos.cost_lamports / LAMPORTS

    candidates = []
    for e in batch["events"]:
        if e["event"] == "TradeEvent":
            mint = e["mint"]
            if mint not in held and mint not in probes and mint not in candidates:
                candidates.append(mint)

    for mint in candidates:
        if len(orders) >= max_orders or slots_free <= 0:
            break
        if exposure >= MAX_EXPOSURE_SOL:
            break
        if not entry_ok(state, mint, tape_of(mint), now):
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(cap, int(STAKE_SOL * LAMPORTS))
        if amount < int(MIN_BUY_SOL * LAMPORTS) or free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        slots_free -= 1
        exposure += amount / LAMPORTS
        held[mint] = Held(now)
        tape_of(mint).entries += 1

    # --- guardrail pacing probes
    if first_ts is not None and last_ts is not None and len(probes) < MAX_PROBES:
        elapsed = max(0, last_ts - first_ts)
        desired = TARGET_COINS * min(1.0, elapsed / PACE_SECS)
        if len(my_coins) < desired and slots_free > 0 and len(orders) < max_orders:
            best = None
            best_rq = 0.0
            for mint, curve in state.curves.items():
                if mint in held or mint in probes or mint in my_coins:
                    continue
                if curve.complete or curve.trades < 5:
                    continue
                rq = curve.real_quote_reserves / LAMPORTS
                if rq > best_rq and state.max_buy_lamports(mint) >= int(PROBE_SOL * LAMPORTS):
                    best = mint
                    best_rq = rq
            if best is not None:
                amount = int(PROBE_SOL * LAMPORTS)
                if free >= amount + tx:
                    orders.append({"side": "buy", "mint": best,
                                   "quote_lamports": amount,
                                   "max_slippage_bps": BUY_SLIP_BPS})
                    probes[best] = False
                    slots_free -= 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
