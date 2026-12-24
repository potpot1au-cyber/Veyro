"""/giveaway create and reroll - button giveaways that survive restarts."""

import logging
import os
import random
import re
import sqlite3
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

logger = logging.getLogger("Vexor.giveaway")

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
MIN_SECONDS = 10
MAX_SECONDS = 30 * 86400


def parse_duration(text):
    """Turn '30m', '2h' or '1d12h' into seconds, or None if invalid."""
    text = text.lower().replace(" ", "")

    if not re.fullmatch(r"(\d{1,7}[smhd])+", text):
        return None

    return sum(
        int(number) * UNITS[unit]
        for number, unit in re.findall(r"(\d+)([smhd])", text)
    )


class GiveawayView(discord.ui.View):
    """Persistent view: one instance handles every giveaway message."""

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Enter",
        emoji="🎉",
        style=discord.ButtonStyle.primary,
        custom_id="veyro:giveaway:enter"
    )
    async def enter(self, interaction, button):
        db = self.cog.db
        message_id = interaction.message.id

        row = db.execute(
            "SELECT ends_at, ended FROM giveaways WHERE message_id=?",
            (message_id,)
        ).fetchone()

        if not row or row["ended"] or row["ends_at"] <= time.time():
            return await interaction.response.send_message(
                "This giveaway has ended.", ephemeral=True
            )

        key = (message_id, interaction.user.id)

        with db:
            removed = db.execute(
                "DELETE FROM giveaway_entries WHERE message_id=? AND user_id=?",
                key
            ).rowcount

            if not removed:
                db.execute(
                    "INSERT INTO giveaway_entries (message_id, user_id) VALUES (?, ?)",
                    key
                )

        await interaction.response.send_message(
            "You left the giveaway." if removed
            else "You're entered! Press the button again to leave.",
            ephemeral=True
        )


class Giveaway(commands.Cog):

    giveaway = app_commands.Group(
        name="giveaway",
        description="Run giveaways.",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True)
    )

    def __init__(self, bot):
        self.bot = bot
        self.db = sqlite3.connect(DB_PATH)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS giveaways (
            message_id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            host_id INTEGER NOT NULL,
            prize TEXT NOT NULL,
            winners INTEGER NOT NULL,
            ends_at REAL NOT NULL,
            ended INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS giveaway_entries (
            message_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            PRIMARY KEY (message_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS giveaway_winners (
            message_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            PRIMARY KEY (message_id, user_id)
        );
        """)
        self.view = GiveawayView(self)

    async def cog_load(self):
        self.bot.add_view(self.view)
        self.check_giveaways.start()

    async def cog_unload(self):
        self.check_giveaways.cancel()
        self.view.stop()
        self.db.close()

    @giveaway.command(name="create", description="Start a new giveaway.")
    @app_commands.describe(
        prize="What the winner gets",
        duration="How long it runs, e.g. 30m, 2h, 1d",
        winners="Number of winners",
        channel="Where to post it (default: this channel)"
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def create(
        self,
        interaction: discord.Interaction,
        prize: app_commands.Range[str, 1, 200],
        duration: str,
        winners: app_commands.Range[int, 1, 20] = 1,
        channel: discord.TextChannel = None
    ):
        seconds = parse_duration(duration)

        if seconds is None or not MIN_SECONDS <= seconds <= MAX_SECONDS:
            return await interaction.response.send_message(
                "Use a duration from 10s to 30d, like `30m`, `2h` or `1d`.",
                ephemeral=True
            )

        channel = channel or interaction.channel

        # The person must be able to post there themselves.
        mine = channel.permissions_for(interaction.user)
        bots = channel.permissions_for(interaction.guild.me)

        if not (mine.view_channel and mine.send_messages):
            return await interaction.response.send_message(
                "You can't post in that channel.", ephemeral=True
            )

        if not (bots.view_channel and bots.send_messages and bots.embed_links):
            return await interaction.response.send_message(
                "I need View Channel, Send Messages and Embed Links there.",
                ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)

        ends_at = int(time.time()) + seconds

        embed = discord.Embed(
            title=f"🎉 {prize}",
            description=(
                "Press **Enter** to join.\n"
                f"**Ends:** <t:{ends_at}:R> (<t:{ends_at}:f>)\n"
                f"**Winners:** {winners}\n"
                f"**Hosted by:** {interaction.user.mention}"
            ),
            color=discord.Color.from_rgb(88, 101, 242)
        )

        message = await channel.send(embed=embed, view=self.view)

        with self.db:
            self.db.execute(
                "INSERT INTO giveaways (message_id, channel_id, host_id, "
                "prize, winners, ends_at) VALUES (?, ?, ?, ?, ?, ?)",
                (message.id, channel.id, interaction.user.id,
                 prize, winners, ends_at)
            )

        await interaction.followup.send(
            f"Giveaway started: {message.jump_url}", ephemeral=True
        )

    @giveaway.command(
        name="reroll",
        description="Draw new winners for an ended giveaway."
    )
    @app_commands.describe(
        message="The giveaway's message link or ID",
        winners="How many new winners to draw"
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def reroll(
        self,
        interaction: discord.Interaction,
        message: str,
        winners: app_commands.Range[int, 1, 20] = 1
    ):
        async def reply(text):
            await interaction.response.send_message(text, ephemeral=True)

        match = re.search(r"(\d{15,20})/?$", message.strip())

        if not match:
            return await reply("Give me the giveaway's message link or ID.")

        row = self.db.execute(
            "SELECT * FROM giveaways WHERE message_id=?",
            (int(match.group(1)),)
        ).fetchone()

        # Only giveaways that belong to this server can be rerolled.
        channel = row and interaction.guild.get_channel(row["channel_id"])

        if not channel:
            return await reply("I can't find that giveaway in this server.")

        if not row["ended"]:
            return await reply("That giveaway hasn't ended yet.")

        pool = [
            entry["user_id"]
            for entry in self.db.execute(
                "SELECT user_id FROM giveaway_entries WHERE message_id=? "
                "AND user_id NOT IN (SELECT user_id FROM giveaway_winners "
                "WHERE message_id=?)",
                (row["message_id"], row["message_id"])
            )
        ]

        if not pool:
            return await reply("There's nobody left to draw from.")

        picked = random.SystemRandom().sample(pool, min(winners, len(pool)))
        names = ", ".join(f"<@{user_id}>" for user_id in picked)

        await interaction.response.defer(ephemeral=True)

        try:
            await channel.get_partial_message(row["message_id"]).reply(
                f"Reroll! Congratulations {names}! You won **{row['prize']}**.",
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=True
                )
            )
        except discord.HTTPException:
            return await interaction.followup.send(
                "I couldn't post the reroll. Check that the giveaway message "
                "still exists and that I can send messages there.",
                ephemeral=True
            )

        self.save_winners(row["message_id"], picked)

        await interaction.followup.send("Rerolled.", ephemeral=True)

    def save_winners(self, message_id, user_ids):
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO giveaway_winners (message_id, user_id) "
                "VALUES (?, ?)",
                [(message_id, user_id) for user_id in user_ids]
            )

    async def finish(self, row):
        channel = (
            self.bot.get_channel(row["channel_id"])
            or await self.bot.fetch_channel(row["channel_id"])
        )
        message = await channel.fetch_message(row["message_id"])

        entries = [
            entry["user_id"]
            for entry in self.db.execute(
                "SELECT user_id FROM giveaway_entries WHERE message_id=?",
                (row["message_id"],)
            )
        ]

        picked = random.SystemRandom().sample(
            entries, min(row["winners"], len(entries))
        )
        names = ", ".join(f"<@{user_id}>" for user_id in picked)

        embed = discord.Embed(
            title=f"🎉 {row['prize']}",
            description=(
                "**Giveaway ended**\n"
                f"**Winners:** {names or 'No entries'}\n"
                f"**Entries:** {len(entries)}\n"
                f"**Hosted by:** <@{row['host_id']}>"
            ),
            color=discord.Color.greyple()
        )

        await message.edit(embed=embed, view=None)

        if picked:
            await message.reply(
                f"Congratulations {names}! You won **{row['prize']}**.",
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=True
                )
            )

            self.save_winners(row["message_id"], picked)

    def mark_ended(self, message_id):
        with self.db:
            self.db.execute(
                "UPDATE giveaways SET ended=1 WHERE message_id=?",
                (message_id,)
            )

    @tasks.loop(seconds=10)
    async def check_giveaways(self):
        due = self.db.execute(
            "SELECT * FROM giveaways WHERE ended=0 AND ends_at<=?",
            (time.time(),)
        ).fetchall()

        for row in due:
            try:
                await self.finish(row)
                self.mark_ended(row["message_id"])

            except (discord.NotFound, discord.Forbidden):
                # Message or channel is gone or closed to the bot.
                self.mark_ended(row["message_id"])

            except Exception:
                logger.exception(
                    "Could not end giveaway %s; will retry.",
                    row["message_id"]
                )

    @check_giveaways.before_loop
    async def before_check(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Giveaway(bot))
