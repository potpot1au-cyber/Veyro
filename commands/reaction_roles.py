"""
Reaction Roles

Lets a server administrator (through the Vexor dashboard) publish a
message in a channel that members can react to in order to receive a
role, and remove their reaction to lose it again.

This module owns no slash or prefix commands. It is a listener-only
extension plus a small set of module-level helper functions that the
dashboard (dashboard/server.py) calls directly to create the Discord
role, publish the message, and manage existing entries - the same
pattern commands/leveling.py uses for its dashboard integration.

Storage: a single `reaction_roles` table in the bot's existing SQLite
database (BOT_DB_PATH), one row per published reaction-role message.
"""

from __future__ import annotations

import os
import re
import logging
import sqlite3
from datetime import datetime, timezone

import discord
from discord.ext import commands

log = logging.getLogger("Vexor.ReactionRoles")

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")

# <a:name:id> (animated) or <:name:id> (static) - the exact form Discord
# uses for custom emoji almost everywhere, including what you get when
# you paste an emoji from the autocomplete into a text box.
CUSTOM_EMOJI_RE = re.compile(r"^<(a)?:([a-zA-Z0-9_]{2,32}):(\d{15,22})>$")


class ReactionRoleError(Exception):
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
            CREATE TABLE IF NOT EXISTS reaction_roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                emoji_type TEXT NOT NULL,
                emoji_raw TEXT NOT NULL,
                emoji_name TEXT,
                emoji_id TEXT,
                role_id INTEGER NOT NULL,
                role_name TEXT NOT NULL,
                created_by INTEGER,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_reaction_roles_guild "
            "ON reaction_roles(guild_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_reaction_roles_message "
            "ON reaction_roles(message_id)"
        )
        conn.commit()
    finally:
        conn.close()


def _query(sql, params=()):
    conn = connect_db()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _execute(sql, params=()):
    conn = connect_db()
    try:
        cursor = conn.execute(sql, params)
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


def list_entries(guild_id):
    return _query(
        "SELECT * FROM reaction_roles WHERE guild_id=? ORDER BY id DESC",
        (guild_id,),
    )


def get_entry(entry_id, guild_id=None):
    if guild_id is not None:
        rows = _query(
            "SELECT * FROM reaction_roles WHERE id=? AND guild_id=?",
            (entry_id, guild_id),
        )
    else:
        rows = _query("SELECT * FROM reaction_roles WHERE id=?", (entry_id,))
    return rows[0] if rows else None


def get_entry_by_message_emoji(message_id, emoji_type, emoji_key):
    if emoji_type == "custom":
        rows = _query(
            "SELECT * FROM reaction_roles WHERE message_id=? "
            "AND emoji_type='custom' AND emoji_id=?",
            (message_id, emoji_key),
        )
    else:
        rows = _query(
            "SELECT * FROM reaction_roles WHERE message_id=? "
            "AND emoji_type='unicode' AND emoji_raw=?",
            (message_id, emoji_key),
        )
    return rows[0] if rows else None


def save_entry(guild_id, channel_id, message_id, parsed, role_id, role_name, created_by):
    _execute(
        "INSERT INTO reaction_roles "
        "(guild_id, channel_id, message_id, emoji_type, emoji_raw, emoji_name, "
        "emoji_id, role_id, role_name, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            guild_id, channel_id, message_id,
            parsed["type"], parsed["raw"], parsed["name"], parsed["id"],
            role_id, role_name, created_by,
            datetime.now(timezone.utc).isoformat(),
        ),
    )


def save_entries(guild_id, channel_id, message_id, pairs, created_by):
    """Save several (role, role_name, parsed) pairs against one message in
    a single transaction, so a multi-role reaction-role message is never
    left half-saved."""

    conn = connect_db()
    try:
        for role, role_name, parsed in pairs:
            conn.execute(
                "INSERT INTO reaction_roles "
                "(guild_id, channel_id, message_id, emoji_type, emoji_raw, emoji_name, "
                "emoji_id, role_id, role_name, created_by, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    guild_id, channel_id, message_id,
                    parsed["type"], parsed["raw"], parsed["name"], parsed["id"],
                    role.id, role_name, created_by,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def rename_entry(entry_id, guild_id, role_name):
    return _execute(
        "UPDATE reaction_roles SET role_name=? WHERE id=? AND guild_id=?",
        (role_name, entry_id, guild_id),
    ) > 0


def delete_entry(entry_id, guild_id):
    return _execute(
        "DELETE FROM reaction_roles WHERE id=? AND guild_id=?",
        (entry_id, guild_id),
    ) > 0


# ================================================================
# EMOJI PARSING
# ================================================================

def parse_emoji(raw, guild):
    """Validate an emoji string and return a dict describing it, or raise
    ReactionRoleError with a message safe to show the user.

    The returned dict always has: type ("unicode" | "custom"), raw (the
    canonical string stored in the database and matched against incoming
    reactions), name, id (None for unicode emoji), display (for messages)
    and discord_emoji (what to pass to Message.add_reaction)."""

    raw = (raw or "").strip()

    if not raw:
        raise ReactionRoleError("Choose an emoji.")

    if len(raw) > 64:
        raise ReactionRoleError("That emoji is too long.")

    match = CUSTOM_EMOJI_RE.match(raw)

    if match:
        _animated, name, emoji_id = match.groups()
        emoji = guild.get_emoji(int(emoji_id))

        if emoji is None:
            raise ReactionRoleError(
                "That custom emoji isn't from this server, so I can't "
                "react with it. Pick an emoji from this server."
            )

        return {
            "type": "custom",
            "raw": str(emoji),
            "name": emoji.name,
            "id": str(emoji.id),
            "display": str(emoji),
            "discord_emoji": emoji,
        }

    if any(ch.isspace() for ch in raw):
        raise ReactionRoleError("Emoji can't contain spaces.")

    if raw.isascii() and raw.isalnum():
        raise ReactionRoleError(
            "That doesn't look like an emoji. Use a standard emoji or a "
            "custom emoji from this server."
        )

    return {
        "type": "unicode",
        "raw": raw,
        "name": None,
        "id": None,
        "display": raw,
        "discord_emoji": raw,
    }


def emoji_key(parsed):
    """A value that uniquely identifies an emoji for duplicate-detection
    purposes, matching how get_entry_by_message_emoji looks entries up."""

    return ("custom", parsed["id"]) if parsed["type"] == "custom" else ("unicode", parsed["raw"])


# ================================================================
# PUBLISHING
# ================================================================

async def send_message(channel, role, role_name, parsed):
    """Send a single-role reaction-role embed and add the bot's own
    reaction to it. Kept for backward compatibility; new publishes go
    through send_multi_message below.

    Raises discord.Forbidden / discord.HTTPException on failure (including
    an invalid/unusable emoji), which the dashboard translates into a
    user-facing error."""

    return await send_multi_message(channel, [(role, role_name, parsed)])


async def send_multi_message(channel, pairs):
    """Send one reaction-role embed listing every (role, role_name, parsed)
    pair and react with each pair's emoji in turn.

    `pairs` must have at least one entry. If reacting with any emoji fails
    partway through, the message is deleted and the exception re-raised,
    the same failure behaviour send_message always had - the dashboard
    shows the error and nothing is saved."""

    lines = [
        f"React with {parsed['display']} to receive the {role.mention} role."
        for role, _role_name, parsed in pairs
    ]

    embed = discord.Embed(
        title="Reaction Roles" if len(pairs) > 1 else "Reaction Role",
        description="\n".join(lines) + "\n\nRemove your reaction to remove the role.",
        color=discord.Color.from_rgb(88, 101, 242),
        timestamp=datetime.now(timezone.utc),
    )
    embed.set_footer(text="Vexor Management System")

    message = await channel.send(embed=embed)

    try:
        for _role, _role_name, parsed in pairs:
            await message.add_reaction(parsed["discord_emoji"])
    except (discord.Forbidden, discord.HTTPException):
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        raise

    return message


# ================================================================
# LISTENERS
# ================================================================

class ReactionRoles(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    def _match(self, payload):
        emoji = payload.emoji

        if emoji.is_custom_emoji():
            return get_entry_by_message_emoji(
                payload.message_id, "custom", str(emoji.id)
            )

        return get_entry_by_message_emoji(
            payload.message_id, "unicode", str(emoji)
        )

    async def _resolve_member(self, guild, payload):
        member = payload.member or guild.get_member(payload.user_id)

        if member is not None:
            return member

        try:
            return await guild.fetch_member(payload.user_id)
        except discord.HTTPException:
            return None

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id is None:
            return

        if self.bot.user and payload.user_id == self.bot.user.id:
            return

        entry = self._match(payload)

        if entry is None:
            return

        guild = self.bot.get_guild(payload.guild_id)

        if guild is None:
            return

        role = guild.get_role(entry["role_id"])

        if role is None:
            log.warning(
                "Reaction role #%s points at a missing role (%s) in guild %s.",
                entry["id"], entry["role_id"], guild.id,
            )
            return

        member = await self._resolve_member(guild, payload)

        if member is None or member.bot or role in member.roles:
            return

        me = guild.me

        if me is None or not me.guild_permissions.manage_roles or role >= me.top_role:
            log.warning(
                "Cannot grant reaction role %s in guild %s: missing "
                "Manage Roles or the role is above my highest role.",
                role.id, guild.id,
            )
            return

        try:
            await member.add_roles(role, reason="Reaction role")
        except discord.HTTPException:
            log.exception("Failed to add reaction role %s to %s.", role.id, member.id)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id is None:
            return

        if self.bot.user and payload.user_id == self.bot.user.id:
            return

        entry = self._match(payload)

        if entry is None:
            return

        guild = self.bot.get_guild(payload.guild_id)

        if guild is None:
            return

        role = guild.get_role(entry["role_id"])

        if role is None:
            return

        member = guild.get_member(payload.user_id)

        if member is None:
            try:
                member = await guild.fetch_member(payload.user_id)
            except discord.HTTPException:
                return

        if member.bot or role not in member.roles:
            return

        me = guild.me

        if me is None or not me.guild_permissions.manage_roles or role >= me.top_role:
            return

        try:
            await member.remove_roles(role, reason="Reaction role removed")
        except discord.HTTPException:
            log.exception("Failed to remove reaction role %s from %s.", role.id, member.id)


async def setup(bot):
    try:
        initialize_database()
        await bot.add_cog(ReactionRoles(bot))

    except Exception:
        log.exception(
            "REACTION ROLES FAILED TO LOAD - reaction role grants/removals "
            "are unavailable."
        )
        raise

    log.info("Reaction roles extension loaded.")
