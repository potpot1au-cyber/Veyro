# commands/economy.py
# VEXOR - ECONOMY SYSTEM
# discord.py 2.x
#
# Self-contained like leveling.py / truth_or_dare.py: owns its own SQLite
# tables in the same shared database file, opens a short-lived connection
# per command instead of holding one open. Commands are still declared with
# hybrid_command (so all the existing ctx-based code below keeps working
# unchanged), but Cog.cog_check blocks text-prefix invocation, so every
# command here is reachable only as a slash command - no changes needed to
# main.py's loader or its shared bot token/db.

import os
import time
import random
import sqlite3
import logging
from datetime import datetime, timezone
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("economy")

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")

# ============================================================
# APPEARANCE (matches main.py's Vexor embed style)
# ============================================================

COLOR = discord.Color.from_rgb(88, 101, 242)
SUCCESS = discord.Color.green()
DANGER = discord.Color.red()
WARNING = discord.Color.orange()

CURRENCY = "🪙"


def make_embed(title, description=None, color=COLOR):
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=datetime.now(timezone.utc)
    )
    embed.set_footer(text="Vexor • Economy")
    return embed


def error_embed(message):
    return make_embed("Error", message, DANGER)


def money(amount):
    return f"{CURRENCY} **{amount:,}**"


# ============================================================
# ECONOMY BALANCE
# ============================================================

STARTING_WALLET = 500

DAILY_COOLDOWN = 24 * 60 * 60
DAILY_MIN, DAILY_MAX = 200, 500

WORK_COOLDOWN = 60 * 60
WORK_MIN, WORK_MAX = 50, 200

MIN_BET = 10

JOBS = [
    "delivered pizzas across town",
    "walked the neighborhood dogs",
    "fixed a broken server rack",
    "wrote code for a client",
    "busked on the street corner",
    "helped a neighbor move furniture",
    "tutored a student in math",
    "cleaned up the town square",
    "repaired a leaking pipe",
    "sold handmade crafts online",
    "mowed a few lawns",
    "worked a shift at the cafe",
]

# Cosmetic/collectible shop catalog. Items don't grant roles or perks on
# their own; they're tracked in the inventory as things to collect and show
# off. (Easy to wire a specific item to a role or perk later if wanted -
# the inventory table already records exactly who owns what.)
SHOP_ITEMS = {
    "fishing_rod": {
        "name": "Fishing Rod",
        "emoji": "🎣",
        "price": 300,
        "description": "A sturdy rod for the economy's next update."
    },
    "lucky_charm": {
        "name": "Lucky Charm",
        "emoji": "🍀",
        "price": 750,
        "description": "Looks lucky. Doesn't actually change the odds."
    },
    "treasure_chest": {
        "name": "Treasure Chest",
        "emoji": "🧰",
        "price": 1200,
        "description": "A chest. What's inside is nothing - it's just a flex."
    },
    "golden_trophy": {
        "name": "Golden Trophy",
        "emoji": "🏆",
        "price": 2500,
        "description": "A shiny trophy for the mantle."
    },
    "crown": {
        "name": "Crown",
        "emoji": "👑",
        "price": 5000,
        "description": "For the richest members of the server."
    },
}


# ============================================================
# DATABASE
# ============================================================

class _ManagedConnection(sqlite3.Connection):
    """Commits/rolls back like the stdlib context manager, but also closes
    the handle on exit - this file shares bot_data.sqlite3 with main.py and
    several other extensions, so connections must not be left open."""

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect_db():
    conn = sqlite3.connect(
        DB_PATH,
        timeout=10,
        factory=_ManagedConnection,
    )
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database():
    with connect_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS economy_users (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                wallet INTEGER NOT NULL DEFAULT 0,
                bank INTEGER NOT NULL DEFAULT 0,
                last_daily REAL NOT NULL DEFAULT 0,
                last_work REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS economy_inventory (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                item_key TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id, item_key)
            )
        """)


def ensure_account(db, guild_id, user_id):
    db.execute("""
        INSERT OR IGNORE INTO economy_users
            (guild_id, user_id, wallet, bank, last_daily, last_work)
        VALUES (?, ?, ?, 0, 0, 0)
    """, (guild_id, user_id, STARTING_WALLET))


def get_account(db, guild_id, user_id):
    ensure_account(db, guild_id, user_id)

    return db.execute(
        "SELECT * FROM economy_users WHERE guild_id=? AND user_id=?",
        (guild_id, user_id)
    ).fetchone()


def try_deduct_wallet(db, guild_id, user_id, amount):
    """Atomic, race-safe debit: fails (returns False) instead of going
    negative if the balance changed between reading and writing."""
    ensure_account(db, guild_id, user_id)

    cur = db.execute("""
        UPDATE economy_users SET wallet = wallet - ?
        WHERE guild_id=? AND user_id=? AND wallet >= ?
    """, (amount, guild_id, user_id, amount))

    return cur.rowcount == 1


def try_deduct_bank(db, guild_id, user_id, amount):
    ensure_account(db, guild_id, user_id)

    cur = db.execute("""
        UPDATE economy_users SET bank = bank - ?
        WHERE guild_id=? AND user_id=? AND bank >= ?
    """, (amount, guild_id, user_id, amount))

    return cur.rowcount == 1


def add_wallet(db, guild_id, user_id, amount):
    ensure_account(db, guild_id, user_id)

    db.execute(
        "UPDATE economy_users SET wallet = wallet + ? WHERE guild_id=? AND user_id=?",
        (amount, guild_id, user_id)
    )


def add_bank(db, guild_id, user_id, amount):
    ensure_account(db, guild_id, user_id)

    db.execute(
        "UPDATE economy_users SET bank = bank + ? WHERE guild_id=? AND user_id=?",
        (amount, guild_id, user_id)
    )


def parse_amount(text):
    try:
        value = int(str(text).replace(",", "").strip())
    except (TypeError, ValueError):
        return None

    return value


def find_shop_item(query):
    key = query.strip().lower().replace(" ", "_")

    if key in SHOP_ITEMS:
        return key, SHOP_ITEMS[key]

    for item_key, data in SHOP_ITEMS.items():
        if data["name"].lower() == query.strip().lower():
            return item_key, data

    return None, None


# ============================================================
# CASINO HELPERS
# ============================================================

RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
SUITS = ["♠", "♥", "♦", "♣"]

RED_NUMBERS = {
    1, 3, 5, 7, 9, 12, 14, 16, 18,
    19, 21, 23, 25, 27, 30, 32, 34, 36
}

SLOT_SYMBOLS = ["🍒", "🍋", "🍇", "🔔", "⭐", "💎"]
SLOT_WEIGHTS = [32, 26, 20, 12, 7, 3]
SLOT_TRIPLE_MULTIPLIER = {
    "🍒": 5, "🍋": 6, "🍇": 8, "🔔": 12, "⭐": 20, "💎": 40
}


def draw_card():
    return (random.choice(RANKS), random.choice(SUITS))


def card_value(rank):
    if rank == "A":
        return 11

    if rank in ("10", "J", "Q", "K"):
        return 10

    return int(rank)


def hand_total(cards):
    total = sum(card_value(rank) for rank, _ in cards)
    aces = sum(1 for rank, _ in cards if rank == "A")

    while total > 21 and aces:
        total -= 10
        aces -= 1

    return total


def format_hand(cards):
    return " ".join(f"{rank}{suit}" for rank, suit in cards)


def is_blackjack(cards):
    return len(cards) == 2 and hand_total(cards) == 21


def resolve_blackjack(player, dealer, bet):
    """Single source of truth for payout, used by the hit/stand buttons,
    the instant-natural-blackjack path, and the on-timeout auto-resolve so
    all three agree. Returns (payout_to_credit, result_text)."""
    player_total = hand_total(player)
    dealer_total = hand_total(dealer)
    player_bj = is_blackjack(player)
    dealer_bj = is_blackjack(dealer)

    if player_total > 21:
        return 0, f"💥 Bust! You lost {money(bet)}."

    if player_bj and dealer_bj:
        return bet, f"🤝 Both have Blackjack - your {money(bet)} bet was returned."

    if player_bj:
        payout = int(bet * 2.5)
        return payout, f"🂡 Blackjack! You won {money(payout)}."

    if dealer_bj:
        return 0, f"Dealer has Blackjack. You lost {money(bet)}."

    if dealer_total > 21:
        payout = bet * 2
        return payout, f"Dealer busts! You won {money(payout)}."

    if player_total > dealer_total:
        payout = bet * 2
        return payout, f"You won {money(payout)}!"

    if player_total == dealer_total:
        return bet, f"🤝 Push - your {money(bet)} bet was returned."

    return 0, f"You lost {money(bet)}."


class BlackjackView(discord.ui.View):

    def __init__(self, cog, ctx, bet):
        super().__init__(timeout=60)

        self.cog = cog
        self.ctx = ctx
        self.bet = bet
        self.player = [draw_card(), draw_card()]
        self.dealer = [draw_card(), draw_card()]
        self.finished = False
        self.message = None

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message(
                "This isn't your game of blackjack.",
                ephemeral=True
            )
            return False

        return True

    def build_embed(self, reveal_dealer=False, result=None):
        embed = make_embed("🂡 Blackjack")

        embed.add_field(
            name=f"{self.ctx.author.display_name}'s Hand ({hand_total(self.player)})",
            value=format_hand(self.player) or "—",
            inline=False
        )

        if reveal_dealer:
            embed.add_field(
                name=f"Dealer's Hand ({hand_total(self.dealer)})",
                value=format_hand(self.dealer),
                inline=False
            )
        else:
            hidden = f"{self.dealer[0][0]}{self.dealer[0][1]} 🂠"
            embed.add_field(name="Dealer's Hand", value=hidden, inline=False)

        embed.add_field(name="Bet", value=money(self.bet), inline=True)

        if result:
            embed.add_field(name="Result", value=result, inline=False)

        return embed

    async def disable_all(self):
        for child in self.children:
            child.disabled = True

    async def settle(self, interaction, play_dealer):
        self.finished = True
        await self.disable_all()

        if play_dealer:
            while hand_total(self.dealer) < 17:
                self.dealer.append(draw_card())

        payout, result_text = resolve_blackjack(self.player, self.dealer, self.bet)

        if payout:
            self.cog.credit_wallet(self.ctx.guild.id, self.ctx.author.id, payout)

        embed = self.build_embed(reveal_dealer=True, result=result_text)

        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()

    @discord.ui.button(label="Hit", style=discord.ButtonStyle.success, emoji="🃏")
    async def hit_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.player.append(draw_card())

        if hand_total(self.player) > 21:
            await self.settle(interaction, play_dealer=False)
        else:
            await interaction.response.edit_message(embed=self.build_embed())

    @discord.ui.button(label="Stand", style=discord.ButtonStyle.secondary, emoji="✋")
    async def stand_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.settle(interaction, play_dealer=True)

    async def on_timeout(self):
        if self.finished:
            return

        self.finished = True
        await self.disable_all()

        while hand_total(self.dealer) < 17:
            self.dealer.append(draw_card())

        payout, result_text = resolve_blackjack(self.player, self.dealer, self.bet)

        if payout:
            self.cog.credit_wallet(self.ctx.guild.id, self.ctx.author.id, payout)

        if self.message is not None:
            embed = self.build_embed(
                reveal_dealer=True,
                result=result_text + "\n*(Auto-resolved after inactivity.)*"
            )

            try:
                await self.message.edit(embed=embed, view=self)
            except discord.HTTPException:
                logger.debug("Could not edit timed-out blackjack message.")


# ============================================================
# COG
# ============================================================

class Economy(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        initialize_database()

    async def cog_check(self, ctx):
        """Every command in this cog is a hybrid_command for convenience,
        but we only want it reachable as a slash command now - so reject
        any invocation that didn't come from an interaction."""
        if ctx.interaction is None:
            raise commands.CheckFailure(
                f"This command is slash-only now - use `/{ctx.command.qualified_name}` instead."
            )
        return True

    def credit_wallet(self, guild_id, user_id, amount):
        with connect_db() as db:
            add_wallet(db, guild_id, user_id, amount)

    # --------------------------------------------------------
    # BALANCE / PROFILE / LEADERBOARD
    # --------------------------------------------------------

    @commands.hybrid_command(
        name="balance",
        aliases=["bal", "wallet"],
        description="Check your or someone else's balance."
    )
    @commands.guild_only()
    @app_commands.describe(member="Whose balance to check (defaults to you).")
    async def balance(self, ctx, member: Optional[discord.Member] = None):
        member = member or ctx.author

        if member.bot:
            return await ctx.send(embed=error_embed("Bots don't have an economy account."))

        with connect_db() as db:
            row = get_account(db, ctx.guild.id, member.id)

        embed = make_embed(f"{member.display_name}'s Balance")
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Wallet", value=money(row["wallet"]), inline=True)
        embed.add_field(name="Bank", value=money(row["bank"]), inline=True)
        embed.add_field(
            name="Net Worth",
            value=money(row["wallet"] + row["bank"]),
            inline=True
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="profile",
        description="View a member's full economy profile."
    )
    @commands.guild_only()
    @app_commands.describe(member="Whose profile to view (defaults to you).")
    async def profile(self, ctx, member: Optional[discord.Member] = None):
        member = member or ctx.author

        if member.bot:
            return await ctx.send(embed=error_embed("Bots don't have an economy account."))

        with connect_db() as db:
            row = get_account(db, ctx.guild.id, member.id)
            net = row["wallet"] + row["bank"]

            rank_row = db.execute("""
                SELECT COUNT(*) + 1 AS rank FROM economy_users
                WHERE guild_id=? AND (wallet + bank) > ?
            """, (ctx.guild.id, net)).fetchone()

            item_row = db.execute("""
                SELECT COALESCE(SUM(quantity), 0) AS total FROM economy_inventory
                WHERE guild_id=? AND user_id=?
            """, (ctx.guild.id, member.id)).fetchone()

        embed = make_embed(f"{member.display_name} • Economy Profile")
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Wallet", value=money(row["wallet"]), inline=True)
        embed.add_field(name="Bank", value=money(row["bank"]), inline=True)
        embed.add_field(name="Net Worth", value=money(net), inline=True)
        embed.add_field(name="Server Rank", value=f"#{rank_row['rank']}", inline=True)
        embed.add_field(name="Items Owned", value=str(item_row["total"]), inline=True)

        await ctx.send(embed=embed)

    def _leaderboard_embed(self, guild):
        with connect_db() as db:
            rows = db.execute("""
                SELECT user_id, (wallet + bank) AS net
                FROM economy_users
                WHERE guild_id=?
                ORDER BY net DESC
                LIMIT 10
            """, (guild.id,)).fetchall()

        if not rows:
            return make_embed(
                "🏆 Richest Members",
                "No one has an account yet. Use `balance` or `daily` to get started!"
            )

        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = []

        for position, row in enumerate(rows, start=1):
            member = guild.get_member(row["user_id"])
            name = member.mention if member else f"<@{row['user_id']}> (left server)"
            rank_label = medals.get(position, f"`#{position}`")

            lines.append(f"{rank_label} {name} — {money(row['net'])}")

        return make_embed("🏆 Richest Members", "\n".join(lines))

    @app_commands.command(
        name="leaderboard",
        description="View the richest members in this server."
    )
    @app_commands.guild_only()
    async def leaderboard_slash(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            embed=self._leaderboard_embed(interaction.guild)
        )

    # --------------------------------------------------------
    # DAILY / WORK
    # --------------------------------------------------------

    @commands.hybrid_command(
        name="daily",
        description="Claim your daily coins."
    )
    @commands.guild_only()
    async def daily(self, ctx):
        now = time.time()

        with connect_db() as db:
            row = get_account(db, ctx.guild.id, ctx.author.id)
            remaining = row["last_daily"] + DAILY_COOLDOWN - now

            if remaining > 0:
                next_time = datetime.fromtimestamp(now + remaining, tz=timezone.utc)

                return await ctx.send(embed=error_embed(
                    "You've already claimed your daily reward. "
                    f"Come back {discord.utils.format_dt(next_time, style='R')}."
                ))

            reward = random.randint(DAILY_MIN, DAILY_MAX)

            db.execute("""
                UPDATE economy_users SET wallet = wallet + ?, last_daily = ?
                WHERE guild_id=? AND user_id=?
            """, (reward, now, ctx.guild.id, ctx.author.id))

        embed = make_embed(
            "Daily Reward",
            f"You claimed your daily reward of {money(reward)}!",
            SUCCESS
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="work",
        description="Work a job for some quick coins."
    )
    @commands.guild_only()
    async def work(self, ctx):
        now = time.time()

        with connect_db() as db:
            row = get_account(db, ctx.guild.id, ctx.author.id)
            remaining = row["last_work"] + WORK_COOLDOWN - now

            if remaining > 0:
                next_time = datetime.fromtimestamp(now + remaining, tz=timezone.utc)

                return await ctx.send(embed=error_embed(
                    "You're still tired from your last job. "
                    f"You can work again {discord.utils.format_dt(next_time, style='R')}."
                ))

            reward = random.randint(WORK_MIN, WORK_MAX)
            job = random.choice(JOBS)

            db.execute("""
                UPDATE economy_users SET wallet = wallet + ?, last_work = ?
                WHERE guild_id=? AND user_id=?
            """, (reward, now, ctx.guild.id, ctx.author.id))

        embed = make_embed(
            "Work Complete",
            f"You {job} and earned {money(reward)}!",
            SUCCESS
        )

        await ctx.send(embed=embed)

    # --------------------------------------------------------
    # PAY / DEPOSIT / WITHDRAW
    # --------------------------------------------------------

    @commands.hybrid_command(
        name="pay",
        description="Send coins from your wallet to another member."
    )
    @commands.guild_only()
    @app_commands.describe(member="Who to pay.", amount="How many coins to send.")
    async def pay(self, ctx, member: discord.Member, amount: int):
        if member.bot:
            return await ctx.send(embed=error_embed("You can't pay a bot."))

        if member.id == ctx.author.id:
            return await ctx.send(embed=error_embed("You can't pay yourself."))

        if amount <= 0:
            return await ctx.send(embed=error_embed("Enter a positive amount."))

        with connect_db() as db:
            if not try_deduct_wallet(db, ctx.guild.id, ctx.author.id, amount):
                return await ctx.send(embed=error_embed(
                    "You don't have that much in your wallet."
                ))

            add_wallet(db, ctx.guild.id, member.id, amount)

        embed = make_embed(
            "Payment Sent",
            f"{ctx.author.mention} paid {member.mention} {money(amount)}.",
            SUCCESS
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="deposit",
        aliases=["dep"],
        description="Move coins from your wallet into your bank."
    )
    @commands.guild_only()
    @app_commands.describe(amount="How many coins, or 'all'.")
    async def deposit(self, ctx, amount: str):
        with connect_db() as db:
            row = get_account(db, ctx.guild.id, ctx.author.id)

            value = row["wallet"] if amount.strip().lower() == "all" else parse_amount(amount)

            if value is None or value <= 0:
                return await ctx.send(embed=error_embed(
                    "Enter a positive amount, or `all`."
                ))

            if not try_deduct_wallet(db, ctx.guild.id, ctx.author.id, value):
                return await ctx.send(embed=error_embed(
                    "You don't have that much in your wallet."
                ))

            add_bank(db, ctx.guild.id, ctx.author.id, value)

        embed = make_embed(
            "Deposit Successful",
            f"You deposited {money(value)} into your bank.",
            SUCCESS
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="withdraw",
        aliases=["with"],
        description="Move coins from your bank into your wallet."
    )
    @commands.guild_only()
    @app_commands.describe(amount="How many coins, or 'all'.")
    async def withdraw(self, ctx, amount: str):
        with connect_db() as db:
            row = get_account(db, ctx.guild.id, ctx.author.id)

            value = row["bank"] if amount.strip().lower() == "all" else parse_amount(amount)

            if value is None or value <= 0:
                return await ctx.send(embed=error_embed(
                    "Enter a positive amount, or `all`."
                ))

            if not try_deduct_bank(db, ctx.guild.id, ctx.author.id, value):
                return await ctx.send(embed=error_embed(
                    "You don't have that much in your bank."
                ))

            add_wallet(db, ctx.guild.id, ctx.author.id, value)

        embed = make_embed(
            "Withdrawal Successful",
            f"You withdrew {money(value)} into your wallet.",
            SUCCESS
        )

        await ctx.send(embed=embed)

    # --------------------------------------------------------
    # SHOP / BUY / INVENTORY
    # --------------------------------------------------------

    @commands.hybrid_command(
        name="shop",
        description="Browse the item shop."
    )
    @commands.guild_only()
    async def shop(self, ctx):
        embed = make_embed(
            "🛒 Vexor Shop",
            "Use `buy <item>` to purchase an item."
        )

        for key, item in SHOP_ITEMS.items():
            embed.add_field(
                name=f"{item['emoji']} {item['name']} — {money(item['price'])}",
                value=f"{item['description']}\n`{key}`",
                inline=False
            )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="buy",
        description="Buy an item from the shop."
    )
    @commands.guild_only()
    @app_commands.describe(item="The item's name.", amount="How many to buy.")
    async def buy(self, ctx, item: str, amount: int = 1):
        key, data = find_shop_item(item)

        if data is None:
            return await ctx.send(embed=error_embed(
                f"No item called `{item}` in the shop. Check `shop` for the list."
            ))

        if amount <= 0:
            return await ctx.send(embed=error_embed("Enter a positive quantity."))

        total_cost = data["price"] * amount

        with connect_db() as db:
            if not try_deduct_wallet(db, ctx.guild.id, ctx.author.id, total_cost):
                return await ctx.send(embed=error_embed(
                    f"You need {money(total_cost)} for that, but don't have "
                    "enough in your wallet."
                ))

            db.execute("""
                INSERT INTO economy_inventory (guild_id, user_id, item_key, quantity)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, item_key)
                DO UPDATE SET quantity = quantity + excluded.quantity
            """, (ctx.guild.id, ctx.author.id, key, amount))

        embed = make_embed(
            "Purchase Successful",
            f"You bought **{amount}x {data['emoji']} {data['name']}** for "
            f"{money(total_cost)}.",
            SUCCESS
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="inventory",
        aliases=["inv"],
        description="View your or someone else's inventory."
    )
    @commands.guild_only()
    @app_commands.describe(member="Whose inventory to view (defaults to you).")
    async def inventory(self, ctx, member: Optional[discord.Member] = None):
        member = member or ctx.author

        with connect_db() as db:
            rows = db.execute("""
                SELECT item_key, quantity FROM economy_inventory
                WHERE guild_id=? AND user_id=? AND quantity > 0
                ORDER BY item_key
            """, (ctx.guild.id, member.id)).fetchall()

        embed = make_embed(f"{member.display_name}'s Inventory")
        embed.set_thumbnail(url=member.display_avatar.url)

        if not rows:
            embed.description = "No items yet. Visit the `shop` to buy some!"
        else:
            for row in rows:
                data = SHOP_ITEMS.get(row["item_key"])
                label = f"{data['emoji']} {data['name']}" if data else row["item_key"]

                embed.add_field(name=label, value=f"x{row['quantity']}", inline=True)

        await ctx.send(embed=embed)

    # --------------------------------------------------------
    # CASINO: COINFLIP / DICE / SLOTS / ROULETTE / BLACKJACK
    # --------------------------------------------------------

    def _place_bet(self, ctx, bet):
        """Shared bet validation + atomic deduction for every casino game.
        Returns an error embed to send (and abort), or None on success."""
        if bet < MIN_BET:
            return error_embed(f"Minimum bet is {money(MIN_BET)}.")

        with connect_db() as db:
            if not try_deduct_wallet(db, ctx.guild.id, ctx.author.id, bet):
                return error_embed(
                    "You don't have enough coins in your wallet for that bet."
                )

        return None

    @commands.hybrid_command(
        name="coinflip",
        aliases=["cf"],
        description="Bet on a coin flip."
    )
    @commands.guild_only()
    @app_commands.describe(bet="How many coins to bet.", choice="heads or tails.")
    async def coinflip(self, ctx, bet: int, choice: Literal["heads", "tails"]):
        failure = self._place_bet(ctx, bet)

        if failure:
            return await ctx.send(embed=failure)

        result = random.choice(["heads", "tails"])
        won = result == choice
        payout = bet * 2 if won else 0

        if payout:
            self.credit_wallet(ctx.guild.id, ctx.author.id, payout)

        embed = make_embed(
            "🪙 Coinflip",
            f"The coin lands on **{result}**.\n\n" + (
                f"🎉 You won {money(payout)}!" if won
                else f"💸 You lost {money(bet)}."
            ),
            SUCCESS if won else DANGER
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="dice",
        description="Roll the dice against Vexor."
    )
    @commands.guild_only()
    @app_commands.describe(bet="How many coins to bet.")
    async def dice(self, ctx, bet: int):
        failure = self._place_bet(ctx, bet)

        if failure:
            return await ctx.send(embed=failure)

        player_roll = random.randint(1, 6)
        bot_roll = random.randint(1, 6)

        if player_roll > bot_roll:
            payout = bet * 2
            outcome = f"🎉 You won {money(payout)}!"
            color = SUCCESS
        elif player_roll == bot_roll:
            payout = bet
            outcome = f"🤝 It's a tie - your {money(bet)} bet was returned."
            color = WARNING
        else:
            payout = 0
            outcome = f"💸 You lost {money(bet)}."
            color = DANGER

        if payout:
            self.credit_wallet(ctx.guild.id, ctx.author.id, payout)

        embed = make_embed(
            "🎲 Dice",
            f"You rolled **{player_roll}** • Vexor rolled **{bot_roll}**\n\n{outcome}",
            color
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="slots",
        description="Spin the slot machine."
    )
    @commands.guild_only()
    @app_commands.describe(bet="How many coins to bet.")
    async def slots(self, ctx, bet: int):
        failure = self._place_bet(ctx, bet)

        if failure:
            return await ctx.send(embed=failure)

        reels = random.choices(SLOT_SYMBOLS, weights=SLOT_WEIGHTS, k=3)

        if reels[0] == reels[1] == reels[2]:
            multiplier = SLOT_TRIPLE_MULTIPLIER[reels[0]]
        elif len(set(reels)) == 2:
            multiplier = 1.5
        else:
            multiplier = 0

        payout = int(bet * multiplier)

        if payout:
            self.credit_wallet(ctx.guild.id, ctx.author.id, payout)

        display = " | ".join(reels)

        if multiplier == 0:
            outcome = f"💸 You lost {money(bet)}."
            color = DANGER
        else:
            outcome = f"🎉 You won {money(payout)}!"
            color = SUCCESS

        embed = make_embed(
            "🎰 Slots",
            f"**[ {display} ]**\n\n{outcome}",
            color
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="roulette",
        description="Bet on red, black, green, or an exact number (0-36)."
    )
    @commands.guild_only()
    @app_commands.describe(
        bet="How many coins to bet.",
        choice="red, black, green, or a number from 0-36."
    )
    async def roulette(self, ctx, bet: int, choice: str):
        choice_norm = choice.strip().lower()
        number_bet = None

        if choice_norm.isdigit():
            number_bet = int(choice_norm)

            if not (0 <= number_bet <= 36):
                return await ctx.send(embed=error_embed(
                    "Pick a number between 0 and 36, or red/black/green."
                ))

        elif choice_norm not in ("red", "black", "green"):
            return await ctx.send(embed=error_embed(
                "Choose `red`, `black`, `green`, or a number from 0-36."
            ))

        failure = self._place_bet(ctx, bet)

        if failure:
            return await ctx.send(embed=failure)

        result = random.randint(0, 36)

        if result == 0:
            result_color = "green"
        elif result in RED_NUMBERS:
            result_color = "red"
        else:
            result_color = "black"

        payout = 0
        won = False

        if number_bet is not None:
            if number_bet == result:
                payout = bet * 36
                won = True
        elif choice_norm == result_color:
            payout = bet * (14 if result_color == "green" else 2)
            won = True

        if payout:
            self.credit_wallet(ctx.guild.id, ctx.author.id, payout)

        color_emoji = {"red": "🔴", "black": "⚫", "green": "🟢"}[result_color]

        embed = make_embed(
            "🎡 Roulette",
            f"The ball lands on **{result}** {color_emoji}\n\n" + (
                f"🎉 You won {money(payout)}!" if won
                else f"💸 You lost {money(bet)}."
            ),
            SUCCESS if won else DANGER
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="blackjack",
        aliases=["bj"],
        description="Play a hand of blackjack against Vexor."
    )
    @commands.guild_only()
    @app_commands.describe(bet="How many coins to bet.")
    async def blackjack(self, ctx, bet: int):
        failure = self._place_bet(ctx, bet)

        if failure:
            return await ctx.send(embed=failure)

        view = BlackjackView(self, ctx, bet)

        if is_blackjack(view.player):
            view.finished = True
            await view.disable_all()

            payout, result_text = resolve_blackjack(view.player, view.dealer, bet)

            if payout:
                self.credit_wallet(ctx.guild.id, ctx.author.id, payout)

            embed = view.build_embed(reveal_dealer=True, result=result_text)
            await ctx.send(embed=embed, view=view)
            return

        embed = view.build_embed()
        view.message = await ctx.send(embed=embed, view=view)

    # --------------------------------------------------------
    # ADMIN: ADD MONEY / RESET MONEY
    # --------------------------------------------------------

    @commands.hybrid_command(
        name="addmoney",
        description="Add (or remove) coins from a member's wallet or bank."
    )
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True)
    @app_commands.describe(
        member="Who to credit or debit.",
        amount="How many coins to add. Use a negative number to remove coins.",
        account="Wallet or bank (defaults to wallet)."
    )
    async def addmoney(
        self,
        ctx,
        member: discord.Member,
        amount: int,
        account: Optional[Literal["wallet", "bank"]] = "wallet"
    ):
        if member.bot:
            return await ctx.send(embed=error_embed("Bots don't have an economy account."))

        if amount == 0:
            return await ctx.send(embed=error_embed("Amount can't be zero."))

        with connect_db() as db:
            if amount > 0:
                (add_wallet if account == "wallet" else add_bank)(
                    db, ctx.guild.id, member.id, amount
                )
            else:
                ok = (try_deduct_wallet if account == "wallet" else try_deduct_bank)(
                    db, ctx.guild.id, member.id, -amount
                )

                if not ok:
                    return await ctx.send(embed=error_embed(
                        f"{member.display_name} doesn't have enough in their {account} for that."
                    ))

            row = get_account(db, ctx.guild.id, member.id)

        verb = "Added" if amount > 0 else "Removed"
        embed = make_embed(
            "💰 Balance Updated",
            f"{verb} {money(abs(amount))} {'to' if amount > 0 else 'from'} "
            f"{member.mention}'s {account}.",
            SUCCESS
        )
        embed.add_field(name="Wallet", value=money(row["wallet"]), inline=True)
        embed.add_field(name="Bank", value=money(row["bank"]), inline=True)

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="resetmoney",
        description="Reset a member's economy account (wallet, bank, cooldowns and inventory)."
    )
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True)
    @app_commands.describe(member="Whose account to reset.")
    async def resetmoney(self, ctx, member: discord.Member):
        if member.bot:
            return await ctx.send(embed=error_embed("Bots don't have an economy account."))

        with connect_db() as db:
            db.execute("""
                UPDATE economy_users
                SET wallet=?, bank=0, last_daily=0, last_work=0
                WHERE guild_id=? AND user_id=?
            """, (STARTING_WALLET, ctx.guild.id, member.id))

            if db.execute("SELECT changes()").fetchone()[0] == 0:
                ensure_account(db, ctx.guild.id, member.id)

            db.execute(
                "DELETE FROM economy_inventory WHERE guild_id=? AND user_id=?",
                (ctx.guild.id, member.id)
            )

        embed = make_embed(
            "♻️ Account Reset",
            f"{member.mention}'s economy account has been reset to a starting "
            f"wallet of {money(STARTING_WALLET)}.",
            SUCCESS
        )

        await ctx.send(embed=embed)


async def setup(bot):
    await bot.add_cog(Economy(bot))
