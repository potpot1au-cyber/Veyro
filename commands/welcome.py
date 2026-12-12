"""
Welcome System & AutoRole

Lets a server administrator (through the Vexor dashboard) configure a
welcome message that is posted automatically whenever a new member joins,
and/or a role that is automatically assigned to every new member.

This module owns no slash or prefix commands. It is a listener-only
extension plus a small set of module-level helper functions that the
dashboard (dashboard/server.py) calls directly to read and update each
server's settings - the same pattern commands/reaction_roles.py and
commands/leveling.py use for their dashboard integration.

Storage: a single `welcome_config` table in the bot's existing SQLite
database (BOT_DB_PATH), one row per server. Since this table lives in the
same database file as every other feature, it is already included in the
Data Centre's automatic snapshot/restore (commands/data_centre.py
discovers tables dynamically), so settings survive restarts/redeploys
exactly like everything else.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from datetime import datetime, timezone

import discord
from discord.ext import commands

log = logging.getLogger("Vexor.Welcome")

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")

COLOR = discord.Color.from_rgb(88, 101, 242)
WARNING = discord.Color.orange()

DEFAULT_MESSAGE = (
    "Welcome {member_mention} to **{server}**! 🎉\n"
    "You're member #{membercount}."
)
DEFAULT_AUTOROLE_NAME = "Newcomer"

# {token} placeholders a welcome message may use.
PLACEHOLDER_RE = re.compile(r"\{(member|member_mention|member_tag|server|membercount)\}")


class WelcomeConfigError(Exception):
    """Raised for input problems the dashboard should show to the user."""


# ================================================================
# DATABASE
# ================================================================

def connect_db():
    # timeout: main.py and other extensions share this database file, so
    # wait a little longer for a lock instead of failing immediately.
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database():
    conn = connect_db()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS welcome_config (
                guild_id INTEGER PRIMARY KEY,
                welcome_enabled INTEGER NOT NULL DEFAULT 0,
                welcome_channel_id INTEGER,
                welcome_message TEXT NOT NULL DEFAULT '',
                autorole_enabled INTEGER NOT NULL DEFAULT 0,
                autorole_id INTEGER,
                updated_at TEXT
            )
        """)
        conn.commit()
    finally:
        conn.close()


def get_config(guild_id: int) -> sqlite3.Row:
    """Returns this guild's row, creating a default (disabled) one first
    if it doesn't exist yet, so callers never have to handle a None."""
    conn = connect_db()
    try:
        row = conn.execute(
            "SELECT * FROM welcome_config WHERE guild_id=?", (guild_id,)
        ).fetchone()
        if row is not None:
            return row

        conn.execute(
            "INSERT INTO welcome_config (guild_id, welcome_message) VALUES (?, ?)",
            (guild_id, DEFAULT_MESSAGE),
        )
        conn.commit()
        return conn.execute(
            "SELECT * FROM welcome_config WHERE guild_id=?", (guild_id,)
        ).fetchone()
    finally:
        conn.close()


def save_config(guild_id: int, **fields) -> sqlite3.Row:
    """Updates only the given columns for this guild (creating the row
    first if needed). Valid keys: welcome_enabled, welcome_channel_id,
    welcome_message, autorole_enabled, autorole_id."""
    allowed = {
        "welcome_enabled", "welcome_channel_id", "welcome_message",
        "autorole_enabled", "autorole_id",
    }
    unknown = set(fields) - allowed
    if unknown:
        raise WelcomeConfigError(f"Unknown setting(s): {', '.join(sorted(unknown))}")

    get_config(guild_id)  # ensure the row exists

    conn = connect_db()
    try:
        set_clause = ", ".join(f"{k}=?" for k in fields)
        conn.execute(
            f"UPDATE welcome_config SET {set_clause}, updated_at=? WHERE guild_id=?",
            (*fields.values(), datetime.now(timezone.utc).isoformat(), guild_id),
        )
        conn.commit()
        return conn.execute(
            "SELECT * FROM welcome_config WHERE guild_id=?", (guild_id,)
        ).fetchone()
    finally:
        conn.close()


def validate_message(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise WelcomeConfigError("Welcome message can't be empty.")
    if len(text) > 1500:
        raise WelcomeConfigError("Welcome message is too long (1500 characters max).")
    return text


def render_message(template: str, member: discord.Member) -> str:
    """Fills {member}, {member_mention}, {member_tag}, {server} and
    {membercount} into a saved welcome message template. Unknown {tokens}
    are left as-is instead of raising, so a typo can't break the join."""
    guild = member.guild
    values = {
        "member": member.display_name,
        "member_mention": member.mention,
        "member_tag": str(member),
        "server": guild.name,
        "membercount": str(guild.member_count),
    }
    return PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], template or DEFAULT_MESSAGE)


def welcome_embed(member: discord.Member, template: str) -> discord.Embed:
    guild = member.guild
    embed = discord.Embed(
        description=render_message(template, member),
        color=COLOR,
        timestamp=datetime.now(timezone.utc),
    )
    embed.set_author(name=f"Welcome to {guild.name}!", icon_url=guild.icon.url if guild.icon else None)
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Member", value=f"{member.mention}", inline=True)
    embed.add_field(name="Member Count", value=f"#{guild.member_count}", inline=True)
    embed.set_footer(text="VEXOR • WELCOME SYSTEM", icon_url=guild.icon.url if guild.icon else None)
    return embed


# ================================================================
# COG
# ================================================================

class Welcome(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return

        guild = member.guild
        config = get_config(guild.id)

        await self._send_welcome(guild, member, config)
        await self._assign_autorole(guild, member, config)

    async def _send_welcome(self, guild, member, config):
        if not config["welcome_enabled"] or not config["welcome_channel_id"]:
            return

        channel = guild.get_channel(config["welcome_channel_id"])
        if not isinstance(channel, discord.TextChannel):
            log.warning(
                "Welcome channel %s no longer exists/isn't a text channel in guild %s.",
                config["welcome_channel_id"], guild.id,
            )
            return

        me = guild.me
        if me is None:
            return
        perms = channel.permissions_for(me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            log.warning(
                "Missing permissions to send the welcome message in #%s (guild %s).",
                channel.name, guild.id,
            )
            return

        try:
            await channel.send(embed=welcome_embed(member, config["welcome_message"]))
        except discord.HTTPException:
            log.exception("Failed to send welcome message in guild %s.", guild.id)

    async def _assign_autorole(self, guild, member, config):
        if not config["autorole_enabled"] or not config["autorole_id"]:
            return

        role = guild.get_role(config["autorole_id"])
        if role is None:
            log.warning(
                "AutoRole %s no longer exists in guild %s; skipping assignment.",
                config["autorole_id"], guild.id,
            )
            return

        me = guild.me
        if me is None or not me.guild_permissions.manage_roles or role >= me.top_role:
            log.warning(
                "Cannot assign AutoRole %s in guild %s: missing Manage Roles or "
                "the role is above my highest role.",
                role.id, guild.id,
            )
            return

        try:
            await member.add_roles(role, reason="AutoRole: new member joined")
        except discord.HTTPException:
            log.exception("Failed to assign AutoRole %s to %s in guild %s.", role.id, member.id, guild.id)


async def setup(bot):
    try:
        initialize_database()
        await bot.add_cog(Welcome(bot))

    except Exception:
        log.exception(
            "WELCOME/AUTOROLE FAILED TO LOAD - welcome messages and "
            "automatic role assignment are unavailable."
        )
        raise

    log.info("Welcome & AutoRole extension loaded.")
