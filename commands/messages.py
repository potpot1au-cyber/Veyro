
import os
import sqlite3
import logging

from pathlib import Path
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("Vexor.Messages")

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")
PH_TIMEZONE = ZoneInfo("Asia/Manila")


class Messages(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

        self.db = sqlite3.connect(
            DB_PATH,
            timeout=30
        )

        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        # Trim this connection's idle page cache from SQLite's ~2MB default to 1MB;
        # message-activity queries are small, so this costs nothing functionally.
        self.db.execute("PRAGMA cache_size = -1024")

        self.db.execute("""
            CREATE TABLE IF NOT EXISTS message_activity (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                channel_name TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        self.db.execute("""
            CREATE INDEX IF NOT EXISTS idx_message_activity_user
            ON message_activity (
                guild_id,
                user_id,
                created_at
            )
        """)

        self.db.commit()

        logger.info("Message tracker loaded successfully.")

    # =========================================
    # RESET TIMERS (daily / weekly / monthly)
    # All three are real calendar boundaries in Philippine time, not
    # rolling windows: daily resets at local midnight, weekly resets
    # every Monday 12:00 AM PH (so a week is Mon-Sun), and monthly
    # resets on the 1st of each month at 12:00 AM PH.
    # =========================================

    @staticmethod
    def _format_countdown(remaining_seconds):

        days, remainder = divmod(remaining_seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)

        if days > 0:
            return f"{days}d {hours:02d}h {minutes:02d}m {seconds:02d}s"

        return f"{hours:02d}h {minutes:02d}m {seconds:02d}s"

    def get_reset_info(self):
        """Daily reset: the next local midnight in Philippine time."""

        now = datetime.now(timezone.utc)
        local_now = now.astimezone(PH_TIMEZONE)

        tomorrow = local_now.date() + timedelta(days=1)

        next_reset_local = datetime.combine(
            tomorrow,
            datetime.min.time(),
            tzinfo=PH_TIMEZONE
        )

        next_reset_utc = next_reset_local.astimezone(
            timezone.utc
        )

        remaining = max(
            0,
            int((next_reset_utc - now).total_seconds())
        )

        return self._format_countdown(remaining), next_reset_local

    def get_weekly_reset_info(self):
        """Weekly reset: the next Monday 12:00 AM in Philippine time, so
        a week always runs Monday through Sunday."""

        now = datetime.now(timezone.utc)
        local_now = now.astimezone(PH_TIMEZONE)
        today = local_now.date()

        # Monday == 0 ... Sunday == 6. If today IS Monday, the upcoming
        # reset is next Monday (7 days from now), not today.
        days_until_next_monday = 7 - today.weekday() if today.weekday() != 0 else 7
        next_monday = today + timedelta(days=days_until_next_monday)

        next_reset_local = datetime.combine(
            next_monday,
            datetime.min.time(),
            tzinfo=PH_TIMEZONE
        )

        next_reset_utc = next_reset_local.astimezone(timezone.utc)
        remaining = max(0, int((next_reset_utc - now).total_seconds()))

        return self._format_countdown(remaining), next_reset_local

    def get_monthly_reset_info(self):
        """Monthly reset: the 1st of next month, 12:00 AM Philippine
        time."""

        now = datetime.now(timezone.utc)
        local_now = now.astimezone(PH_TIMEZONE)
        today = local_now.date()

        if today.month == 12:
            next_month_start = today.replace(year=today.year + 1, month=1, day=1)
        else:
            next_month_start = today.replace(month=today.month + 1, day=1)

        next_reset_local = datetime.combine(
            next_month_start,
            datetime.min.time(),
            tzinfo=PH_TIMEZONE
        )

        next_reset_utc = next_reset_local.astimezone(timezone.utc)
        remaining = max(0, int((next_reset_utc - now).total_seconds()))

        return self._format_countdown(remaining), next_reset_local

    # =========================================
    # TIME PERIODS
    # Real calendar boundaries (PH time), not rolling windows: a
    # "weekly" count only covers THIS Mon-Sun week and a "monthly"
    # count only covers THIS calendar month, so both actually reset
    # instead of sliding forward one day at a time.
    # =========================================

    def get_periods(self):

        now = datetime.now(timezone.utc)
        local_now = now.astimezone(PH_TIMEZONE)
        today = local_now.date()

        local_midnight = datetime.combine(
            today,
            datetime.min.time(),
            tzinfo=PH_TIMEZONE
        )

        daily_start = local_midnight.astimezone(
            timezone.utc
        )

        monday_this_week = today - timedelta(days=today.weekday())

        weekly_start = datetime.combine(
            monday_this_week,
            datetime.min.time(),
            tzinfo=PH_TIMEZONE
        ).astimezone(timezone.utc)

        month_start_date = today.replace(day=1)

        monthly_start = datetime.combine(
            month_start_date,
            datetime.min.time(),
            tzinfo=PH_TIMEZONE
        ).astimezone(timezone.utc)

        return (
            daily_start.isoformat(),
            weekly_start.isoformat(),
            monthly_start.isoformat()
        )

    # =========================================
    # RECORD MESSAGES
    # =========================================

    def record_message(self, message):

        created_at = message.created_at.replace(
            tzinfo=timezone.utc
        ).isoformat()

        self.db.execute("""
            INSERT INTO message_activity (
                guild_id,
                user_id,
                channel_id,
                channel_name,
                created_at
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            message.guild.id,
            message.author.id,
            message.channel.id,
            getattr(message.channel, "name", "unknown"),
            created_at
        ))

        self.db.commit()

    # =========================================
    # COUNT MESSAGES
    # =========================================

    def get_count(self, guild_id, user_id, start):

        result = self.db.execute("""
            SELECT COUNT(*) AS total
            FROM message_activity
            WHERE guild_id = ?
            AND user_id = ?
            AND created_at >= ?
        """, (
            guild_id,
            user_id,
            start
        )).fetchone()

        return result["total"]

    def get_global_count(self, user_id):
        """All-time message count for this user, summed across every
        guild Vexor has tracked them in - not scoped to one server
        and not reset on any schedule. This is the "Global" stat; the
        Daily/Weekly/Monthly stats stay scoped to the current server and
        reset on their own calendar boundaries."""

        result = self.db.execute("""
            SELECT COUNT(*) AS total
            FROM message_activity
            WHERE user_id = ?
        """, (
            user_id,
        )).fetchone()

        return result["total"]

    # =========================================
    # CREATE STATISTICS EMBED
    # =========================================

    def create_embed(self, guild, user):

        daily, weekly, monthly = self.get_periods()

        daily_count = self.get_count(
            guild.id,
            user.id,
            daily
        )

        weekly_count = self.get_count(
            guild.id,
            user.id,
            weekly
        )

        monthly_count = self.get_count(
            guild.id,
            user.id,
            monthly
        )

        # Global = this user's all-time activity across every server
        # Vexor is in. Unlike Daily/Weekly/Monthly, this never resets.
        global_count = self.get_global_count(user.id)

        countdown, next_reset = self.get_reset_info()
        weekly_countdown, weekly_next_reset = self.get_weekly_reset_info()
        monthly_countdown, monthly_next_reset = self.get_monthly_reset_info()

        embed = discord.Embed(
            title="📊 Message Statistics",
            description=(
                f"Personal activity statistics for {user.mention}"
            ),
            color=discord.Color.blurple(),
            timestamp=datetime.now(timezone.utc)
        )

        embed.set_thumbnail(
            url=user.display_avatar.url
        )

        # GLOBAL (all-time, every server)

        embed.add_field(
            name="🌐 Global Messages",
            value=f"**{global_count:,}**",
            inline=True
        )

        # DAILY

        embed.add_field(
            name="☀️ Daily Messages",
            value=f"**{daily_count:,}**",
            inline=True
        )

        # WEEKLY

        embed.add_field(
            name="📅 Weekly Messages",
            value=f"**{weekly_count:,}**",
            inline=True
        )

        # MONTHLY

        embed.add_field(
            name="🗓️ Monthly Messages",
            value=f"**{monthly_count:,}**",
            inline=True
        )

        # RESET TIMERS

        embed.add_field(
            name="⏳ Daily Reset",
            value=(
                f"```{countdown}```"
                f"{discord.utils.format_dt(next_reset, style='t')} "
                f"({discord.utils.format_dt(next_reset, style='R')})"
            ),
            inline=True
        )

        embed.add_field(
            name="⏳ Weekly Reset",
            value=(
                f"```{weekly_countdown}```"
                f"{discord.utils.format_dt(weekly_next_reset, style='f')} "
                f"({discord.utils.format_dt(weekly_next_reset, style='R')})"
            ),
            inline=True
        )

        embed.add_field(
            name="⏳ Monthly Reset",
            value=(
                f"```{monthly_countdown}```"
                f"{discord.utils.format_dt(monthly_next_reset, style='f')} "
                f"({discord.utils.format_dt(monthly_next_reset, style='R')})"
            ),
            inline=True
        )

        embed.add_field(
            name="​",
            value="**Timezone:** Philippine Time (UTC+8) • Weeks run Mon-Sun, months reset on the 1st.",
            inline=False
        )

        embed.set_footer(
            text="Vexor • Global Message Tracker"
        )

        return embed

    # =========================================
    # SLASH COMMAND
    # =========================================

    @app_commands.command(
        name="messages",
        description="View your message activity statistics."
    )
    @app_commands.guild_only()
    async def messages_slash(
        self,
        interaction: discord.Interaction
    ):

        embed = self.create_embed(
            interaction.guild,
            interaction.user
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=True
        )

    # =========================================
    # TRACKING
    # =========================================

    @commands.Cog.listener()
    async def on_message(self, message):

        if message.author.bot:
            return

        if not message.guild:
            return

        try:

            self.record_message(message)

        except sqlite3.Error:

            logger.exception(
                "Failed to record message activity."
            )

    # =========================================
    # CLEANUP
    # =========================================

    def cog_unload(self):

        self.db.close()

        logger.info("Message tracker unloaded.")


async def setup(bot):

    await bot.add_cog(Messages(bot))
