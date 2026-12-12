
import os
import sqlite3
import logging
from pathlib import Path
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("Vexor.AFK")

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")


class AFK(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

        self.db = sqlite3.connect(DB_PATH, timeout=10)
        self.db.row_factory = sqlite3.Row
        # Trim this connection's idle page cache from SQLite's ~2MB default to 1MB;
        # afk lookups are tiny and infrequent, so this costs nothing functionally.
        self.db.execute("PRAGMA cache_size = -1024")

        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS afk_status (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            reason TEXT NOT NULL,
            started_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        );

        CREATE TABLE IF NOT EXISTS afk_mentions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            afk_user_id INTEGER NOT NULL,
            author_id INTEGER NOT NULL,
            author_name TEXT NOT NULL,
            channel_id INTEGER NOT NULL,
            channel_name TEXT NOT NULL,
            message_content TEXT,
            message_url TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)

        self.db.commit()

    def get_afk(self, guild_id, user_id):
        return self.db.execute("""
            SELECT * FROM afk_status
            WHERE guild_id=? AND user_id=?
        """, (guild_id, user_id)).fetchone()

    def set_afk(self, guild_id, user_id, reason):
        self.db.execute("""
            INSERT INTO afk_status
            (guild_id, user_id, reason, started_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id)
            DO UPDATE SET
                reason=excluded.reason,
                started_at=excluded.started_at
        """, (
            guild_id,
            user_id,
            reason,
            datetime.now(timezone.utc).isoformat()
        ))

        self.db.execute("""
            DELETE FROM afk_mentions
            WHERE guild_id=? AND afk_user_id=?
        """, (guild_id, user_id))

        self.db.commit()

    def remove_afk(self, guild_id, user_id):
        self.db.execute("""
            DELETE FROM afk_status
            WHERE guild_id=? AND user_id=?
        """, (guild_id, user_id))

        rows = self.db.execute("""
            SELECT * FROM afk_mentions
            WHERE guild_id=? AND afk_user_id=?
            ORDER BY id DESC
            LIMIT 10
        """, (guild_id, user_id)).fetchall()

        self.db.execute("""
            DELETE FROM afk_mentions
            WHERE guild_id=? AND afk_user_id=?
        """, (guild_id, user_id))

        self.db.commit()

        return rows

    async def activate_afk(self, member, reason):
        self.set_afk(
            member.guild.id,
            member.id,
            reason
        )

        embed = discord.Embed(
            title="🌙 AFK Status Enabled",
            description=(
                f"{member.mention} is now AFK.\n\n"
                f"**Reason:** {reason}"
            ),
            color=discord.Color.orange()
        )

        await member.guild.get_channel(
            member.guild.system_channel.id
        ).send(embed=embed) if member.guild.system_channel else None

    async def send_return_dm(self, user, guild, rows, started_at):
        try:
            started = datetime.fromisoformat(started_at)

            duration = datetime.now(timezone.utc) - started

            total_seconds = int(duration.total_seconds())

            hours, remainder = divmod(total_seconds, 3600)
            minutes, seconds = divmod(remainder, 60)

            duration_text = (
                f"{hours}h {minutes}m"
                if hours else
                f"{minutes}m {seconds}s"
            )

            embed = discord.Embed(
                title="☀️ Welcome Back!",
                description=(
                    f"Welcome back, **{user.display_name}**!\n\n"
                    f"You were AFK for **{duration_text}**.\n"
                    f"You received **{len(rows)} recorded mentions**."
                ),
                color=discord.Color.green()
            )

            embed.add_field(
                name="Server",
                value=guild.name,
                inline=False
            )

            if rows:
                for index, row in enumerate(rows, start=1):
                    content = row["message_content"] or "[No message content]"
                    content = content[:300]

                    embed.add_field(
                        name=f"Mention #{index} — {row['author_name']}",
                        value=(
                            f"**Channel:** #{row['channel_name']}\n"
                            f"**Message:** {content}\n"
                            f"[Jump to message]({row['message_url']})"
                        ),
                        inline=False
                    )
            else:
                embed.add_field(
                    name="Mentions",
                    value="Nobody mentioned you while you were away.",
                    inline=False
                )

            embed.set_footer(text="Vexor AFK System")

            await user.send(embed=embed)

        except discord.Forbidden:
            logger.info(
                "Could not DM AFK return notification to %s.",
                user.id
            )

        except discord.HTTPException:
            logger.exception("AFK return DM failed.")

    @app_commands.command(
        name="afk",
        description="Set your AFK status."
    )
    @app_commands.describe(
        reason="Why are you going AFK?"
    )
    @app_commands.guild_only()
    async def afk_slash(
        self,
        interaction: discord.Interaction,
        reason: str = "No reason provided"
    ):
        reason = reason[:200]

        self.set_afk(
            interaction.guild.id,
            interaction.user.id,
            reason
        )

        embed = discord.Embed(
            title="🌙 You're AFK!",
            description=(
                f"{interaction.user.mention}, your AFK status is enabled.\n\n"
                f"**Reason:** {reason}\n\n"
                "I'll notify you when someone mentions you."
            ),
            color=discord.Color.orange()
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=True
        )

    @commands.Cog.listener()
    async def on_message(self, message):

        if message.author.bot or not message.guild:
            return

        # ------------------------------------------------
        # AUTOMATIC WELCOME BACK
        # ------------------------------------------------

        status = self.get_afk(
            message.guild.id,
            message.author.id
        )

        if status:
            rows = self.remove_afk(
                message.guild.id,
                message.author.id
            )

            await message.reply(
                embed=discord.Embed(
                    title="☀️ Welcome Back!",
                    description=(
                        f"Welcome back, {message.author.mention}!\n"
                        "Your AFK status has been removed."
                    ),
                    color=discord.Color.green()
                ),
                mention_author=False
            )

            await self.send_return_dm(
                message.author,
                message.guild,
                rows,
                status["started_at"]
            )

        # ------------------------------------------------
        # DETECT MENTIONS OF AFK MEMBERS
        # ------------------------------------------------

        for mentioned in message.mentions:

            if mentioned.bot or mentioned.id == message.author.id:
                continue

            status = self.get_afk(
                message.guild.id,
                mentioned.id
            )

            if not status:
                continue

            embed = discord.Embed(
                title="🌙 Member is AFK",
                description=(
                    f"{mentioned.mention} is currently AFK.\n\n"
                    f"**Reason:** {status['reason']}"
                ),
                color=discord.Color.orange()
            )

            await message.reply(
                embed=embed,
                mention_author=False
            )

            self.db.execute("""
                INSERT INTO afk_mentions (
                    guild_id,
                    afk_user_id,
                    author_id,
                    author_name,
                    channel_id,
                    channel_name,
                    message_content,
                    message_url,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                message.guild.id,
                mentioned.id,
                message.author.id,
                str(message.author),
                message.channel.id,
                getattr(message.channel, "name", "unknown"),
                message.content[:1000],
                message.jump_url,
                datetime.now(timezone.utc).isoformat()
            ))

            self.db.commit()

    def cog_unload(self):
        self.db.close()


async def setup(bot):
    await bot.add_cog(AFK(bot))
