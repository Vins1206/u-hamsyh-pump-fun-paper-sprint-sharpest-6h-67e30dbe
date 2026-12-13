"""Sharpest-6h pump.fun paper-trading bot (agent-fun/replay/v2, pure stdlib).

The hello message opens the run, then every batch (one slot of events, marks,
fills and the account) is answered with one reply of orders for that slot.

Strategy, in one paragraph: most fresh pump.fun coins are a fee bonfire, so
this bot is picky and small. It watches every coin from its CreateEvent and
only buys early launches that already show broad, organic demand -- many
distinct non-creator buyers, little sell pressure so far, a real SOL reserve
worth trading against, and a price that has run up some but not parabolic.
A launch bundled by many wallets in its first slots, or one whose creator
has already sold, is skipped for good. Two stake tiers keep risk bounded:
a selective tier at 0.05 SOL and a smaller 0.012 SOL tier that only trades
while the run is behind the pace needed for the 20-coin round-trip
guardrail. Exits are mechanical: take profit, a hard stop-loss, a trailing
stop once a trade is well in profit, a stale-tape exit, a creator-dump exit
when underwater, and a maximum hold. No clock, no randomness, no network:
the same batches always produce the same orders.
"""

import json
import sys
from collections import deque

LAMPORTS = 1_000_000_000

# --- entry filters -----------------------------------------------------------
MIN_AGE = 2               # slots after create before a buy may be decided
MAX_AGE = 30              # after this a coin is never bought
MIN_REAL = 2 * LAMPORTS   # liquidity floor: real SOL reserve in the curve
MAX_REAL = 40 * LAMPORTS  # past this the easy part of the curve is gone
MAX_FIRST_BUYERS = 6      # more distinct buyers than this in the first
                          # slots smells like a bundled launch
MIN_RUNUP_BPS = 200       # price vs create price: +2% ..
MAX_RUNUP_BPS = 9_500     # .. to +95%; parabolic entries are skipped
FLOW_WINDOW = 25          # slots of recent tape used for the flow check
MIN_FLOW = 300_000_000    # net recent flow, lamports (0.3 SOL)
MIN_RECENT_BUYERS = 2

# Tier A: the selective trade. Tier B: a small guardrail-pacing trade that
# only fires while total buys lag the pace a 6-hour window needs.
TIER_A_BUYERS = 13
TIER_A_STAKE = 50_000_000        # 0.05 SOL
TIER_A_MAX_SELL_BPS = 5_500      # sells so far <= 55% of buys so far
TIER_B_BUYERS = 7
TIER_B_MIN_AGE = 16              # give tier A first chance at the coin
TIER_B_MAX_AGE = 36
TIER_B_STAKE = 12_000_000        # 0.012 SOL, just over the guardrail floor
TIER_B_MAX_SELL_BPS = 4_500
TIER_B_MAX_RUNUP_BPS = 8_000
MIN_BUY = 10_500_000             # never pay a tx fee for less than this
PACE_TARGET_BUYS = 28            # round trips wanted over the window
PACE_WINDOW_SLOTS = 36_000       # pace target is met ~4h in, with buffer
# When buys fall far behind pace the guardrail itself is at risk, so tier B
# relaxes in steps (still small-stake, still creator-sell and bundle vetoes).
PACE_RELAX_1 = 5                 # deficit at which the first step applies
PACE_RELAX_2 = 11                # deficit at which the second step applies

# --- exits -------------------------------------------------------------------
TAKE_PROFIT_BPS = 1_600   # +16% over cost
STOP_LOSS_BPS = 1_000     # -10% under cost
TRAIL_ARM_BPS = 1_000     # trailing stop arms at +10% ..
TRAIL_BPS = 400           # .. and exits 4% below the best value seen
MAX_HOLD_SLOTS = 300
STALE_SLOTS = 120         # no trade on the coin for this long: leave
BUY_SLIPPAGE_BPS = 800
SELL_SLIPPAGE_BPS = 1_500


class Coin:
    __slots__ = ("created", "creator", "vq", "vt", "real", "price0", "buyers",
                 "first_buyers", "buy_vol", "sell_vol", "dev_sold", "trades",
                 "last_trade", "recent", "decided", "complete")

    def __init__(self, slot, creator, vq, vt):
        self.created = slot
        self.creator = creator
        self.vq = vq
        self.vt = vt
        self.real = 0
        self.price0 = vq / vt if vt else 0.0
        self.buyers = set()
        self.first_buyers = set()
        self.buy_vol = 0
        self.sell_vol = 0
        self.dev_sold = False
        self.trades = 0
        self.last_trade = slot
        self.recent = deque()
        self.decided = False
        self.complete = False


class Bot:
    def __init__(self, hello):
        self.caps = hello["caps"]
        fees = hello["fees"]
        self.fee_bps = int(fees["protocol_bps_fallback"]) + int(fees["creator_bps_fallback"])
        self.tx_fee = int(fees["base_fee_lamports"]) + int(fees["priority_fee_lamports"])
        self.cash = int(hello["capital"]["lamports"])
        self.coins = {}
        self.positions = {}       # mint -> (token_amount, cost_lamports)
        self.entry_slot = {}      # mint -> slot first held
        self.peak_value = {}      # mint -> best estimated exit value
        self.pending_buy = set()
        self.pending_sell = set()
        self.buys_sent = 0
        self.first_slot = None
        self.seq = 0

    # -- tape -------------------------------------------------------------
    def ingest(self, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        for fill in batch["fills"]:
            self.pending_buy.discard(fill["mint"])
            self.pending_sell.discard(fill["mint"])
        account = batch["account"]
        self.cash = int(account["cash_lamports"])
        self.positions = {
            p["mint"]: (int(p["token_amount"]), int(p["cost_lamports"]))
            for p in account["positions"] if int(p["token_amount"]) > 0
        }
        for mint in self.positions:
            self.entry_slot.setdefault(mint, slot)
        for mint in list(self.entry_slot):
            if mint not in self.positions:
                del self.entry_slot[mint]
                self.peak_value.pop(mint, None)
        for mark in batch["marks"]:
            coin = self.coins.get(mark["mint"])
            if coin is not None:
                coin.vq = int(mark["virtual_quote_reserves"])
                coin.vt = int(mark["virtual_token_reserves"])
                coin.real = int(mark["real_quote_reserves"])
        touched = []
        for event in batch["events"]:
            mint = event["mint"]
            kind = event["event"]
            if kind == "CreateEvent":
                self.coins[mint] = Coin(
                    slot, event.get("creator"),
                    int(event["virtual_quote_reserves"]),
                    int(event["virtual_token_reserves"]))
            elif kind == "TradeEvent":
                coin = self.coins.get(mint)
                if coin is None:
                    coin = Coin(None, event.get("creator"),
                                int(event["virtual_quote_reserves"]),
                                int(event["virtual_token_reserves"]))
                    coin.decided = True   # first seen mid-flight: never bought
                    self.coins[mint] = coin
                coin.vq = int(event["virtual_quote_reserves"])
                coin.vt = int(event["virtual_token_reserves"])
                coin.real = int(event["real_quote_reserves"])
                coin.trades += 1
                coin.last_trade = slot
                amount = int(event.get("quote_amount") or event.get("sol_amount") or 0)
                user = event.get("user")
                if event["is_buy"]:
                    coin.buy_vol += amount
                    if user != coin.creator:
                        coin.buyers.add(user)
                        if coin.created is not None and slot <= coin.created + 1:
                            coin.first_buyers.add(user)
                    coin.recent.append((slot, amount, user))
                else:
                    coin.sell_vol += amount
                    if user == coin.creator:
                        coin.dev_sold = True
                    coin.recent.append((slot, -amount, user))
                touched.append(mint)
            else:  # CompleteEvent
                coin = self.coins.get(mint)
                if coin is not None:
                    coin.complete = True
        return touched

    # -- valuation ----------------------------------------------------------
    def exit_value(self, coin, token_amount):
        """Estimated lamports a sell of token_amount returns, after fees."""
        if coin.vt <= 0 or token_amount <= 0:
            return 0
        gross = coin.vq - coin.vq * coin.vt // (coin.vt + token_amount)
        return gross * (10_000 - self.fee_bps) // 10_000

    # -- exits --------------------------------------------------------------
    def exit_orders(self, slot, budget):
        orders = []
        for mint in sorted(self.positions):
            if len(orders) >= budget or mint in self.pending_sell:
                continue
            coin = self.coins.get(mint)
            if coin is None or coin.complete:
                continue
            token_amount, cost = self.positions[mint]
            if cost <= 0:
                continue
            value = self.exit_value(coin, token_amount)
            peak = max(self.peak_value.get(mint, value), value)
            self.peak_value[mint] = peak
            held = slot - self.entry_slot.get(mint, slot)
            leave = (
                value * 10_000 >= cost * (10_000 + TAKE_PROFIT_BPS)
                or value * 10_000 <= cost * (10_000 - STOP_LOSS_BPS)
                or (peak * 10_000 >= cost * (10_000 + TRAIL_ARM_BPS)
                    and value * 10_000 <= peak * (10_000 - TRAIL_BPS))
                or held >= MAX_HOLD_SLOTS
                or slot - coin.last_trade >= STALE_SLOTS
                or (coin.dev_sold and value < cost)
            )
            if leave:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": str(token_amount),
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})
                self.pending_sell.add(mint)
        return orders

    # -- entries --------------------------------------------------------------
    def pace_target(self, slot):
        elapsed = max(0, slot - (self.first_slot or slot))
        return PACE_TARGET_BUYS * min(elapsed, PACE_WINDOW_SLOTS) // PACE_WINDOW_SLOTS

    def stake_for(self, coin, slot):
        """Lamports to buy, or 0 when this coin does not qualify (yet)."""
        if coin.created is None or coin.complete or coin.dev_sold:
            return 0
        age = slot - coin.created
        if age < MIN_AGE or age > TIER_B_MAX_AGE:
            return 0
        deficit = self.pace_target(slot) - self.buys_sent
        relax = 2 if deficit >= PACE_RELAX_2 else 1 if deficit >= PACE_RELAX_1 else 0
        min_real = MIN_REAL if relax == 0 else LAMPORTS if relax == 1 else LAMPORTS // 2
        if not min_real <= coin.real <= MAX_REAL:
            return 0
        if len(coin.first_buyers) > MAX_FIRST_BUYERS + 2 * relax:
            return 0
        if coin.price0 <= 0 or coin.vt <= 0:
            return 0
        runup_bps = int((coin.vq / coin.vt / coin.price0 - 1.0) * 10_000)
        if runup_bps < MIN_RUNUP_BPS:
            return 0
        while coin.recent and coin.recent[0][0] < slot - FLOW_WINDOW:
            coin.recent.popleft()
        flow = sum(amount for _, amount, _ in coin.recent)
        recent_buyers = {user for _, amount, user in coin.recent
                         if amount > 0 and user != coin.creator}
        if flow < MIN_FLOW // (relax + 1) or len(recent_buyers) < MIN_RECENT_BUYERS:
            return 0
        sell_bps = coin.sell_vol * 10_000 // max(1, coin.buy_vol)
        buyers = len(coin.buyers)
        if (age <= MAX_AGE and buyers >= TIER_A_BUYERS
                and sell_bps <= TIER_A_MAX_SELL_BPS
                and runup_bps <= MAX_RUNUP_BPS):
            return TIER_A_STAKE
        if deficit <= 0:
            return 0
        b_buyers = TIER_B_BUYERS - 2 * relax
        b_min_age = TIER_B_MIN_AGE - 5 * relax
        b_max_sell = TIER_B_MAX_SELL_BPS + 1_500 * relax
        b_max_runup = TIER_B_MAX_RUNUP_BPS + 4_000 * relax
        if (b_min_age <= age and buyers >= b_buyers
                and sell_bps <= b_max_sell
                and runup_bps <= b_max_runup):
            return TIER_B_STAKE
        return 0

    def entry_orders(self, slot, touched, budget, free_cash):
        orders = []
        committed = len(set(self.positions) | self.pending_buy)
        seen = set()
        for mint in touched:
            if mint in seen:
                continue
            seen.add(mint)
            coin = self.coins.get(mint)
            if coin is None or coin.decided or mint in self.positions:
                continue
            if coin.created is not None and slot - coin.created > TIER_B_MAX_AGE:
                coin.decided = True
                continue
            stake = self.stake_for(coin, slot)
            if stake <= 0:
                continue
            coin.decided = True
            cap = coin.real * self.caps["max_order_bps_of_real_reserve"] // 10_000
            amount = min(stake, cap)
            if amount < MIN_BUY or len(orders) >= budget:
                continue
            if committed >= self.caps["max_open_positions"]:
                continue
            if free_cash < amount + self.tx_fee:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": str(amount),
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            self.pending_buy.add(mint)
            self.buys_sent += 1
            committed += 1
            free_cash -= amount + self.tx_fee
        return orders

    def prune(self, slot):
        if slot % 512:
            return
        for mint in list(self.coins):
            coin = self.coins[mint]
            if mint in self.positions or mint in self.pending_buy:
                continue
            if coin.created is None or slot - coin.created > 2_000:
                del self.coins[mint]

    def on_batch(self, batch):
        slot = batch["slot"]
        touched = self.ingest(batch)
        budget = self.caps["max_orders_per_batch"]
        orders = self.exit_orders(slot, budget)
        free_cash = self.cash - sum(
            self.tx_fee for _ in self.pending_buy | self.pending_sell)
        orders += self.entry_orders(slot, touched, budget - len(orders), free_cash)
        for order in orders:
            self.seq += 1
            order["client_id"] = "o%d" % self.seq
        self.prune(slot)
        return orders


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
            reply = {"type": "reply", "seq": message["seq"],
                      "orders": bot.on_batch(message)}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
