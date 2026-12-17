"""Selective momentum bot for the make.fun pump.fun 6 hour paper sprint.

The bot tracks every coin the replay creates: its real SOL reserves, its trades, its buy and sell
flow, the distinct wallets buying it and the price path. It buys only coins that are still alive
and showing real demand, meaning several distinct buyers in the last few trades, buys dominating
sells, a price near its recent peak rather than deep in a dump, and a fresh trade in the last few
slots. Sizing is 0.04 SOL, trimmed to the market's per coin cap of 1 percent of real reserves and
to free cash, and never under 0.02 SOL so each round trip clears the guardrail floor. Positions
leave on a take profit, a trailing stop armed once they are well up, a hard stop, or a time and
stagnation exit, so the five slots keep turning over and dozens of coins complete a round trip.
Every order is guarded against the position cap, orders already in flight, completed curves and
cash.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (vendor is on sys.path after the line above)

SOL = makefun_bot.LAMPORTS_PER_SOL
BPS = makefun_bot.BPS

# Sizing, the brief's balanced variant: 0.02 SOL on a coin with real reserves, the larger 0.05 on
# one deep enough that the market's cap allows it, and never under 0.02 so a round trip clears the
# guardrail's 0.01 SOL floor.
BASE_SIZE = 2 * SOL // 100
MIN_SIZE = 2 * SOL // 100
MAX_SIZE = 5 * SOL // 100

# Entry: a live coin with demand from several wallets, priced near its recent peak.
MIN_RESERVES = 3 * SOL      # real quote reserves a coin must hold before it is considered
RUNNER_RESERVES = 20 * SOL  # a coin this liquid gets the larger size
MIN_TRADES = 10
USER_WINDOW = 12            # trades looked at for distinct buyers and buy share
MIN_USERS = 4               # distinct wallets buying in that window
MIN_BUY_SHARE = 75          # percent of those trades that are buys
HISTORY = 24                # trades kept for the peak price and the reserve path
MAX_QUIET_SLOTS = 10        # a trade must be this recent
MIN_AGE_SLOTS = 60
MAX_AGE_SLOTS = 2000
PULLBACK_MIN = 3            # percent below the recent peak price, at least
PULLBACK_LIMIT = 25         # percent below the recent peak price, at most
GROWTH_LOOKBACK = 6         # trades back for the reserve growth check
MIN_GROWTH_PERCENT = 100    # reserves now as a percent of that observation
REQUIRE_LAST_BUY = True

# Exit: take profit, trailing stop, hard stop, time and stagnation.
TAKE_PROFIT = 99            # percent; the trailing stop normally leaves first
TRAIL_ARM = 10              # percent gain that arms the trailing stop
TRAIL_GIVE_BACK = 8         # percent given back from the peak gain to leave
STOP_LOSS = -12             # percent
FLOW_WINDOW = 6             # trades looked at to spot the buying flow turning
MAX_HOLD_SLOTS = 1200
STALL_SLOTS = 300
COOLDOWN_SLOTS = 150        # after a round trip on the same coin

BUY_SLIPPAGE_BPS = 2500
SELL_SLIPPAGE_BPS = 10000

FEE_BPS = 125               # protocol 95 + creator 30, paid on each curve fill


class Coin:
    """What the bot remembers about one bonding curve."""

    __slots__ = (
        "mint",
        "created_slot",
        "last_slot",
        "trades",
        "buys",
        "sells",
        "history",
        "peak_price",
        "complete",
        "blocked_until",
        "entry_slot",
        "peak_gain",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.created_slot = slot
        self.last_slot = slot
        self.trades = 0
        self.buys = 0
        self.sells = 0
        # (slot, is_buy, user, price, real_quote_reserves), newest last
        self.history = []
        self.peak_price = 0.0
        self.complete = False
        self.blocked_until = -1
        self.entry_slot = -1
        self.peak_gain = 0.0

    def note_trade(self, slot, is_buy, user, price, reserves):
        self.trades += 1
        self.last_slot = slot
        if is_buy:
            self.buys += 1
        else:
            self.sells += 1
        self.history.append((slot, is_buy, user, price, reserves))
        if len(self.history) > HISTORY:
            del self.history[0]
        if price > self.peak_price:
            self.peak_price = price


coins = {}


def _ceil_div(a, b):
    return -(-a // b)


def _sell_proceeds(state, curve, tokens):
    """Lamports the market pays for selling tokens on curve now, after curve fees and the tx fee."""
    if tokens <= 0:
        return 0
    vq = curve.virtual_quote_reserves
    vt = curve.virtual_token_reserves
    if vt <= 0:
        return 0
    gross = tokens * vq // (vt + tokens)
    fee = _ceil_div(gross * FEE_BPS, BPS)
    return gross - fee - state.tx_fee_lamports()


def _gain(state, coin, holding):
    curve = state.curves.get(coin.mint)
    if curve is None or holding.cost_lamports <= 0:
        return None
    net = _sell_proceeds(state, curve, holding.token_amount)
    return (net - holding.cost_lamports) * 100.0 / holding.cost_lamports


def _note_events(batch):
    for event in batch["events"]:
        mint = event["mint"]
        kind = event["event"]
        slot = event["slot"]
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot)
            coins[mint] = coin
        if kind == "CreateEvent":
            continue
        if kind == "TradeEvent":
            vq = int(event["virtual_quote_reserves"])
            vt = int(event["virtual_token_reserves"])
            price = vq / vt if vt > 0 else 0.0
            coin.note_trade(slot, bool(event["is_buy"]), event.get("user", ""), price,
                            int(event["real_quote_reserves"]))
        else:
            coin.complete = True


def _pending_sides(state):
    """Mints with a buy or a sell still in flight, so the bot never doubles up on one coin."""
    buying = set()
    selling = set()
    for order in state.pending.values():
        if order.order["side"] == "buy":
            buying.add(order.order["mint"])
        else:
            selling.add(order.order["mint"])
    return buying, selling


def _exits(state, batch, selling):
    slot = batch["slot"]
    orders = []
    for mint in sorted(state.positions):
        if mint in selling:
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot)
            coins[mint] = coin
        holding = state.positions[mint]
        if coin.complete or holding.token_amount <= 0:
            continue
        if coin.entry_slot < 0:
            coin.entry_slot = slot
            coin.peak_gain = 0.0
        gain = _gain(state, coin, holding)
        if gain is None:
            continue
        if gain > coin.peak_gain:
            coin.peak_gain = gain
        leave = False
        if gain >= TAKE_PROFIT:
            leave = True
        elif gain <= STOP_LOSS:
            leave = True
        elif coin.peak_gain >= TRAIL_ARM and gain <= coin.peak_gain - TRAIL_GIVE_BACK:
            leave = True
        elif slot - coin.last_slot >= STALL_SLOTS:
            leave = True
        elif slot - coin.entry_slot >= MAX_HOLD_SLOTS:
            leave = True
        elif gain > 0 and len(coin.history) >= FLOW_WINDOW:
            # the flow that justified the entry has turned: while the position is still green
            # it pays to leave now rather than wait for the stop to take the gain back
            recent = coin.history[-FLOW_WINDOW:]
            buys = 0
            for trade in recent:
                if trade[1]:
                    buys += 1
            if buys * 2 < FLOW_WINDOW:
                leave = True
        if not leave:
            continue
        orders.append(
            {
                "side": "sell",
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            }
        )
    return orders


def _signal(state, coin, slot, min_reserves):
    """True when this coin shows demand from several wallets rather than a single wallet's spike."""
    if coin.complete or coin.blocked_until > slot:
        return False
    age = slot - coin.created_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return False
    if coin.trades < MIN_TRADES:
        return False
    if slot - coin.last_slot > MAX_QUIET_SLOTS:
        return False
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete:
        return False
    if curve.real_quote_reserves < min_reserves:
        return False
    window = coin.history[-USER_WINDOW:]
    if len(window) < USER_WINDOW:
        return False
    buys = 0
    users = set()
    for _slot, is_buy, user, _price, _res in window:
        if is_buy:
            buys += 1
            users.add(user)
    if buys * 100 < MIN_BUY_SHARE * len(window):
        return False
    if len(users) < MIN_USERS:
        return False
    if REQUIRE_LAST_BUY and not window[-1][1]:
        return False
    price = window[-1][3]
    if coin.peak_price > 0:
        if price * 100 < (100 - PULLBACK_LIMIT) * coin.peak_price:
            return False
        if price * 100 > (100 - PULLBACK_MIN) * coin.peak_price:
            return False
    if len(coin.history) < GROWTH_LOOKBACK + 1:
        return False
    reference = coin.history[-1 - GROWTH_LOOKBACK][4]
    if reference > 0 and curve.real_quote_reserves * 100 < MIN_GROWTH_PERCENT * reference:
        return False
    return True


def _entries(state, batch, buying, slots, free):
    slot = batch["slot"]
    candidates = []
    for mint in coins:
        if mint in state.positions or mint in buying:
            continue
        coin = coins[mint]
        cap = state.max_buy_lamports(mint)
        size = min(BASE_SIZE, cap)
        curve = state.curves.get(mint)
        if curve is not None and curve.real_quote_reserves >= RUNNER_RESERVES:
            size = min(MAX_SIZE, cap)
        if size < MIN_SIZE:
            continue
        if not _signal(state, coin, slot, max(size * BPS // 100, MIN_RESERVES)):
            continue
        candidates.append((curve.real_quote_reserves, coin.trades, mint, size))
    candidates.sort()
    orders = []
    tx = state.tx_fee_lamports()
    limit = state.hello["caps"]["max_orders_per_batch"]
    for _res, _trades, mint, size in candidates:
        if slots <= 0 or len(orders) >= limit:
            break
        amount = min(size, MAX_SIZE, free - tx)
        if amount < MIN_SIZE:
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            }
        )
        free -= amount + tx
        slots -= 1
    return orders


def on_batch(state, batch):
    _note_events(batch)
    slot = batch["slot"]

    for mint, coin in coins.items():
        if mint in state.positions:
            if coin.entry_slot < 0:
                coin.entry_slot = slot
        elif coin.entry_slot >= 0:
            coin.entry_slot = -1
            coin.peak_gain = 0.0
            coin.blocked_until = slot + COOLDOWN_SLOTS

    buying, selling = _pending_sides(state)
    orders = _exits(state, batch, selling)

    caps = state.hello["caps"]
    slots = caps["max_open_positions"] - state.committed_position_count()
    free = state.free_cash_lamports()
    for _order in orders:
        free -= state.tx_fee_lamports()
    if slots > 0:
        orders.extend(_entries(state, batch, buying, slots, free))
    return orders


def on_done(state, done):
    pass


if __name__ == "__main__":
    makefun_bot.run(on_batch, on_done=on_done)
