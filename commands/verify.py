"""
CAPTCHA Member Verification
============================

Gate new members behind a math CAPTCHA before they can see the rest of
the server. This module owns its own commands, views, modals and
database tables - it does not read or modify anything belonging to
another extension (quarantine, tickets, welcome, leveling, etc.).

Commands  (all under the "/verify" group, Manage Server required)
-------------------------------------------------------------
/verify setup   Create (or reuse) the Unverified/Verified roles and the
                verification channel, lock down every other channel for
                Unverified, and publish the verification panel. Safe to
                re-run at any time - it reuses whatever already exists
                instead of creating duplicates. Pass
                restrict_existing_members:true to also give every
                current (non-bot, non-Verified) member the Unverified
                role, so the whole server has to pass the CAPTCHA -
                not just people who join afterward. Off by default.
/verify disable Safely turn the system off: stop gating new members,
                lift the channel restriction everywhere, and disable the
                panel button. Roles and the channel are left in place so
                re-running setup picks the same configuration back up.
/verify config  Show the current configuration and basic stats.
/verify reset   Strip a member's verification so they have to redo the
                CAPTCHA (e.g. after a role mixup or a support ticket).

Verification flow
------------------
1. A new (non-bot) member joins -> automatically given the Unverified
   role (commands/welcome.py's AutoRole is a separate, unrelated
   feature; this listener only ever touches the Unverified role).
2. The Unverified role is denied View Channel on every channel except
   the verification channel, so that's the only thing they can see.
3. They press "Verify" on the public panel embed.
4. A private (ephemeral) modal opens with one randomly generated math
   question (addition, subtraction or multiplication) and a single
   text box for the answer. The correct answer is never sent to the
   client - it's kept server-side in the database and compared on
   submit, so the question can't be read out of the interaction and
   answered without solving it.
5. Up to `max_attempts` tries are allowed per question cycle. Getting
   it wrong generates a brand new question (no retrying the same one).
   Exhausting every attempt locks the member out for `timeout_seconds`
   before they can request a new question.
6. On a correct answer: Unverified is removed, Verified is added, and
   the member gets a private success message.

Only ever the interacting member themself - interaction.user, never a
client-supplied ID - is looked up, challenged and (on success)
re-roled. There is no code path through which one member's button
click or modal submission can affect another member's verification
state.

Storage
-------
Everything lives in four tables inside the bot's existing shared
database (BOT_DB_PATH) - the same file/approach commands/tickets.py and
commands/welcome.py use. Because it's the same database file, it's
already covered by commands/data_centre.py's automatic snapshot/restore
with no changes needed there.

    verify_config    one row per guild: roles, channel, panel message,
                     max attempts, timeout, enabled flag.
    verify_pending   one row per member currently holding an
                     unanswered question (the answer, not the display
                     text that was shown to the client).
    verify_attempts  per-member running attempt count + lockout expiry.
    verify_log       timestamps of successful verifications, for
                     /verify config's stats line and for /verify reset
                     to clean up after itself.

Designed to be dashboard-ready later: every piece of state (config,
pending questions, attempts, verification log) is plain rows in the
shared SQLite database behind get_config()/save_config() style
functions, exactly like welcome.py and leveling.py already expose to
the dashboard. A dashboard page can read/write these tables directly
without this module needing to change. list_enabled_guilds() is the
one cross-server exception to "one guild at a time" - it backs the
dashboard's Owner-Only verification audit page, which needs to see
every server that has verification turned on, not just one.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

log = logging.getLogger("Vexor.Verify")

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")

COLOR = discord.Color.from_rgb(88, 101, 242)
SUCCESS = discord.Color.green()
DANGER = discord.Color.red()
WARNING = discord.Color.orange()

DEFAULT_UNVERIFIED_ROLE_NAME = "Unverified"
DEFAULT_VERIFIED_ROLE_NAME = "Verified"
DEFAULT_CHANNEL_NAME = "verification"

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_TIMEOUT_SECONDS = 60

# Fixed, never-changing custom_id so the button keeps working for every
# panel message, forever, across restarts (see Verify.cog_load below).
PANEL_BUTTON_CUSTOM_ID = "vexor_verify_button"

PANEL_EMBED_TITLE = "🔒 Server Verification"
SETUP_REASON = "Vexor verification setup"


class VerifyConfigError(Exception):
    """Raised for setup problems that should be shown to the admin."""


# ================================================================
# DATABASE
# ================================================================

def get_db() -> sqlite3.Connection:
    # timeout: this file is shared with main.py and other extensions,
    # so wait a little for a lock instead of failing immediately.
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database() -> None:
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS verify_config (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0,
                unverified_role_id INTEGER,
                verified_role_id INTEGER,
                channel_id INTEGER,
                panel_message_id INTEGER,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                timeout_seconds INTEGER NOT NULL DEFAULT 60,
                created_at TEXT,
                updated_at TEXT
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS verify_pending (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                question TEXT NOT NULL,
                answer INTEGER NOT NULL,
                expires_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS verify_attempts (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                locked_until TEXT,
                PRIMARY KEY (guild_id, user_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS verify_log (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                verified_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
        """)


def get_config(guild_id: int) -> Optional[sqlite3.Row]:
    with get_db() as db:
        return db.execute(
            "SELECT * FROM verify_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()


def list_enabled_guilds() -> list[sqlite3.Row]:
    """Every guild currently running verification (enabled=1), for the
    dashboard's Owner-Only verification audit page - a cross-server
    view, unlike everything else in this module which only ever looks
    at one guild at a time."""
    with get_db() as db:
        return db.execute(
            "SELECT * FROM verify_config WHERE enabled=1 ORDER BY guild_id"
        ).fetchall()


def save_config(guild_id: int, **fields) -> sqlite3.Row:
    """Insert-or-update the given columns for this guild. Valid keys:
    enabled, unverified_role_id, verified_role_id, channel_id,
    panel_message_id, max_attempts, timeout_seconds."""
    allowed = {
        "enabled", "unverified_role_id", "verified_role_id", "channel_id",
        "panel_message_id", "max_attempts", "timeout_seconds",
    }
    unknown = set(fields) - allowed
    if unknown:
        raise VerifyConfigError(f"Unknown setting(s): {', '.join(sorted(unknown))}")

    now = datetime.now(timezone.utc).isoformat()

    with get_db() as db:
        existing = db.execute(
            "SELECT guild_id FROM verify_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()

        if existing is None:
            db.execute(
                "INSERT INTO verify_config (guild_id, created_at, updated_at) "
                "VALUES (?, ?, ?)",
                (guild_id, now, now)
            )

        if fields:
            set_clause = ", ".join(f"{key}=?" for key in fields)
            db.execute(
                f"UPDATE verify_config SET {set_clause}, updated_at=? "
                f"WHERE guild_id=?",
                (*fields.values(), now, guild_id)
            )
        else:
            db.execute(
                "UPDATE verify_config SET updated_at=? WHERE guild_id=?",
                (now, guild_id)
            )

        return db.execute(
            "SELECT * FROM verify_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()


def store_pending(guild_id: int, user_id: int, question: str, answer: int, expires_in: int) -> None:
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()

    with get_db() as db:
        db.execute("""
            INSERT INTO verify_pending (guild_id, user_id, question, answer, expires_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                question=excluded.question,
                answer=excluded.answer,
                expires_at=excluded.expires_at
        """, (guild_id, user_id, question, answer, expires_at))


def pop_pending(guild_id: int, user_id: int) -> Optional[sqlite3.Row]:
    """Fetch and delete the pending question in one go, so the exact
    same question can never be answered twice."""
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM verify_pending WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)
        ).fetchone()

        db.execute(
            "DELETE FROM verify_pending WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)
        )

        return row


def get_attempt_state(guild_id: int, user_id: int) -> Optional[sqlite3.Row]:
    with get_db() as db:
        return db.execute(
            "SELECT * FROM verify_attempts WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)
        ).fetchone()


def reset_attempts(guild_id: int, user_id: int) -> None:
    with get_db() as db:
        db.execute(
            "DELETE FROM verify_attempts WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)
        )


def register_failed_attempt(guild_id: int, user_id: int, max_attempts: int, lockout_seconds: int) -> sqlite3.Row:
    """Increments the attempt counter and, once max_attempts is reached,
    sets a lockout expiry. Returns the row as it stands after the update."""
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM verify_attempts WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)
        ).fetchone()

        attempts = (row["attempts"] if row else 0) + 1
        locked_until = None

        if attempts >= max_attempts:
            locked_until = (
                datetime.now(timezone.utc) + timedelta(seconds=lockout_seconds)
            ).isoformat()

        db.execute("""
            INSERT INTO verify_attempts (guild_id, user_id, attempts, locked_until)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                attempts=excluded.attempts,
                locked_until=excluded.locked_until
        """, (guild_id, user_id, attempts, locked_until))

        return db.execute(
            "SELECT * FROM verify_attempts WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)
        ).fetchone()


def seconds_until_unlocked(row: Optional[sqlite3.Row]) -> int:
    """0 if not locked (or the lock already expired), else seconds left."""
    if row is None or not row["locked_until"]:
        return 0

    remaining = (
        datetime.fromisoformat(row["locked_until"]) - datetime.now(timezone.utc)
    ).total_seconds()

    return max(0, round(remaining))


def log_verified(guild_id: int, user_id: int) -> None:
    with get_db() as db:
        db.execute("""
            INSERT INTO verify_log (guild_id, user_id, verified_at)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                verified_at=excluded.verified_at
        """, (guild_id, user_id, datetime.now(timezone.utc).isoformat()))


def clear_log(guild_id: int, user_id: int) -> None:
    with get_db() as db:
        db.execute(
            "DELETE FROM verify_log WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)
        )


def count_verified(guild_id: int) -> int:
    with get_db() as db:
        row = db.execute(
            "SELECT COUNT(*) AS total FROM verify_log WHERE guild_id=?",
            (guild_id,)
        ).fetchone()

    return row["total"]


# ================================================================
# CAPTCHA GENERATION
# ================================================================

def generate_captcha() -> tuple[str, int]:
    """Returns (question_text, answer). question_text is short enough
    to fit in a Modal TextInput label (45-char Discord limit) and
    always resolves to a non-negative integer."""
    operation = random.choice(("+", "-", "*"))

    if operation == "+":
        a, b = random.randint(1, 50), random.randint(1, 50)
        answer = a + b

    elif operation == "-":
        a = random.randint(10, 50)
        b = random.randint(1, a)
        answer = a - b

    else:
        a, b = random.randint(2, 12), random.randint(2, 12)
        answer = a * b

    return f"{a} {operation} {b} = ?", answer


def parse_answer(raw: str) -> Optional[int]:
    raw = raw.strip().replace(" ", "")

    if raw.startswith("+"):
        raw = raw[1:]

    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


# ================================================================
# CHANNEL / ROLE HELPERS
# ================================================================

async def get_or_create_role(
    guild: discord.Guild,
    existing_role_id: Optional[int],
    default_name: str,
    *,
    color: discord.Color = discord.Color.default(),
) -> discord.Role:
    if existing_role_id:
        role = guild.get_role(existing_role_id)
        if role:
            return role

    role = discord.utils.get(guild.roles, name=default_name)
    if role:
        return role

    return await guild.create_role(
        name=default_name,
        color=color,
        hoist=False,
        mentionable=False,
        reason=SETUP_REASON
    )


async def get_or_create_channel(
    guild: discord.Guild,
    existing_channel_id: Optional[int],
    requested_channel: Optional[discord.TextChannel],
    default_name: str,
) -> discord.TextChannel:
    if requested_channel is not None:
        return requested_channel

    if existing_channel_id:
        channel = guild.get_channel(existing_channel_id)
        if isinstance(channel, discord.TextChannel):
            return channel

    channel = discord.utils.get(guild.text_channels, name=default_name)
    if channel:
        return channel

    return await guild.create_text_channel(
        default_name,
        reason=SETUP_REASON
    )


def deny_overwrite_for(channel, role: discord.Role) -> discord.PermissionOverwrite:
    """Starts from whatever overwrite this channel already has for this
    role (so unrelated flags someone set by hand are preserved) and
    only touches the handful of permissions that gate visibility."""
    overwrite = channel.overwrites_for(role)
    overwrite.view_channel = False
    overwrite.send_messages = False
    overwrite.send_messages_in_threads = False
    overwrite.create_public_threads = False
    overwrite.create_private_threads = False
    overwrite.read_message_history = False
    overwrite.connect = False
    return overwrite


def allow_overwrite_for(channel, role: discord.Role) -> discord.PermissionOverwrite:
    overwrite = channel.overwrites_for(role)
    overwrite.view_channel = True
    overwrite.send_messages = False
    overwrite.read_message_history = True
    overwrite.add_reactions = False
    return overwrite


def clear_overwrite_for(channel, role: discord.Role) -> Optional[discord.PermissionOverwrite]:
    """Removes only the flags this cog sets, leaving any other
    customization on that channel's overwrite for the role intact. If
    nothing is left in the overwrite afterward, returns None so the
    caller can drop the overwrite entirely."""
    overwrite = channel.overwrites_for(role)
    overwrite.view_channel = None
    overwrite.send_messages = None
    overwrite.send_messages_in_threads = None
    overwrite.create_public_threads = None
    overwrite.create_private_threads = None
    overwrite.read_message_history = None
    overwrite.connect = None

    if overwrite.is_empty():
        return None

    return overwrite


async def apply_lockdown(guild: discord.Guild, unverified_role: discord.Role, verification_channel: discord.TextChannel) -> int:
    """Denies the Unverified role view access on every channel except
    the verification channel. Returns how many channels failed to
    update (setup still succeeds; the admin is told the count)."""
    failures = 0

    for index, channel in enumerate(guild.channels):
        if channel.id == verification_channel.id:
            continue

        try:
            await channel.set_permissions(
                unverified_role,
                overwrite=deny_overwrite_for(channel, unverified_role),
                reason=SETUP_REASON
            )
        except discord.Forbidden:
            failures += 1
        except discord.HTTPException:
            failures += 1

        if index % 5 == 4:
            await asyncio.sleep(0.3)

    try:
        await verification_channel.set_permissions(
            unverified_role,
            overwrite=allow_overwrite_for(verification_channel, unverified_role),
            reason=SETUP_REASON
        )
    except discord.HTTPException:
        failures += 1

    return failures


async def lift_lockdown(guild: discord.Guild, unverified_role: discord.Role) -> int:
    """Removes every overwrite this cog added for the Unverified role
    (used by /verify disable). Returns the failure count."""
    failures = 0

    for index, channel in enumerate(guild.channels):
        if unverified_role not in channel.overwrites:
            continue

        try:
            remaining = clear_overwrite_for(channel, unverified_role)
            await channel.set_permissions(
                unverified_role,
                overwrite=remaining,
                reason="Vexor verification disabled"
            )
        except discord.HTTPException:
            failures += 1

        if index % 5 == 4:
            await asyncio.sleep(0.3)

    return failures


async def apply_unverified_to_existing_members(
    guild: discord.Guild,
    unverified_role: discord.Role,
    verified_role: discord.Role,
) -> dict:
    """Gives every current (non-bot) member the Unverified role first,
    so everyone has to pass the CAPTCHA - not just people who join
    after setup. Skips bots, anyone already Verified, and anyone who
    already has Unverified. Rate-limited and resilient to per-member
    failures (a missing-permissions member doesn't stop the sweep).
    Returns {"added": int, "skipped": int, "failures": int}."""
    added = 0
    skipped = 0
    failures = 0

    for index, member in enumerate(guild.members):
        if member.bot or verified_role in member.roles or unverified_role in member.roles:
            skipped += 1
            continue

        try:
            await member.add_roles(unverified_role, reason="Verification setup - existing member")
            added += 1
        except discord.Forbidden:
            failures += 1
        except discord.HTTPException:
            failures += 1

        if index % 5 == 4:
            await asyncio.sleep(0.3)

    return {"added": added, "skipped": skipped, "failures": failures}


def hierarchy_problem(guild: discord.Guild, *roles: discord.Role) -> Optional[str]:
    me = guild.me
    if me is None:
        return "I can't see my own member object in this server yet. Try again in a moment."

    if not me.guild_permissions.manage_roles:
        return "I need the **Manage Roles** permission."

    if not me.guild_permissions.manage_channels:
        return "I need the **Manage Channels** permission."

    for role in roles:
        if role >= me.top_role:
            return (
                f"My highest role is below {role.mention}. "
                "Move Vexor's bot role above both the Unverified and "
                "Verified roles in Server Settings → Roles, then run "
                "`/verify setup` again."
            )

    return None


# ================================================================
# SHARED SETUP / DISABLE / RESET LOGIC
#
# Pulled out of the slash commands so the dashboard (dashboard/server.py)
# can drive the exact same behavior - role/channel creation, lockdown,
# panel publishing, safe disable, member reset - through plain function
# calls instead of duplicating any of it. The slash commands below are
# thin wrappers that call these and format the result for Discord; the
# dashboard formats the same result as JSON. Neither path can drift out
# of sync with the other because there's only one implementation.
# ================================================================

async def run_setup(
    bot: commands.Bot,
    guild: discord.Guild,
    *,
    channel: Optional[discord.TextChannel] = None,
    unverified_role: Optional[discord.Role] = None,
    verified_role: Optional[discord.Role] = None,
    max_attempts: Optional[int] = None,
    timeout_seconds: Optional[int] = None,
    restrict_existing_members: bool = False,
) -> dict:
    """Creates/reuses roles + channel, locks the server down, saves
    config and publishes (or refreshes) the panel. Always returns a
    dict - never raises - so callers never need their own try/except
    around Discord's API. On failure: {"ok": False, "error": str}.
    On success: {"ok": True, "unverified_role", "verified_role",
    "channel", "panel_message", "failures", "max_attempts",
    "timeout_seconds", "existing_members"}.

    When restrict_existing_members is True, every current (non-bot,
    non-Verified) member is given Unverified too, so the whole server
    has to pass the CAPTCHA - not just people who join afterward.
    "existing_members" is None unless that was requested.
    """
    existing = get_config(guild.id)

    try:
        u_role = unverified_role or await get_or_create_role(
            guild,
            existing["unverified_role_id"] if existing else None,
            DEFAULT_UNVERIFIED_ROLE_NAME,
            color=discord.Color.greyple()
        )
        v_role = verified_role or await get_or_create_role(
            guild,
            existing["verified_role_id"] if existing else None,
            DEFAULT_VERIFIED_ROLE_NAME,
            color=discord.Color.green()
        )
    except discord.Forbidden:
        return {"ok": False, "error": "I don't have permission to create roles. Grant Vexor **Manage Roles** and run this again."}

    if u_role.id == v_role.id:
        return {"ok": False, "error": "The Unverified and Verified roles can't be the same role. Pick two different roles, or leave both unset so I create them."}

    problem = hierarchy_problem(guild, u_role, v_role)
    if problem:
        return {"ok": False, "error": problem}

    try:
        verify_channel = await get_or_create_channel(
            guild,
            existing["channel_id"] if existing else None,
            channel,
            DEFAULT_CHANNEL_NAME
        )
    except discord.Forbidden:
        return {"ok": False, "error": "I don't have permission to create channels. Grant Vexor **Manage Channels** and run this again."}

    failures = await apply_lockdown(guild, u_role, verify_channel)

    existing_members_result = None
    if restrict_existing_members:
        existing_members_result = await apply_unverified_to_existing_members(guild, u_role, v_role)

    resolved_max_attempts = max_attempts if max_attempts is not None else (
        existing["max_attempts"] if existing else DEFAULT_MAX_ATTEMPTS
    )
    resolved_timeout_seconds = timeout_seconds if timeout_seconds is not None else (
        existing["timeout_seconds"] if existing else DEFAULT_TIMEOUT_SECONDS
    )

    save_config(
        guild.id,
        enabled=1,
        unverified_role_id=u_role.id,
        verified_role_id=v_role.id,
        channel_id=verify_channel.id,
        max_attempts=resolved_max_attempts,
        timeout_seconds=resolved_timeout_seconds,
    )

    # Publish (or refresh) the panel - never a second copy.
    panel_message = None

    if existing and existing["panel_message_id"]:
        try:
            panel_message = await verify_channel.fetch_message(existing["panel_message_id"])
        except (discord.NotFound, discord.Forbidden):
            panel_message = None

    try:
        if panel_message and panel_message.author.id == bot.user.id:
            await panel_message.edit(embed=panel_embed(guild), view=VerifyPanelView())
        else:
            panel_message = await verify_channel.send(
                embed=panel_embed(guild),
                view=VerifyPanelView()
            )
    except discord.HTTPException:
        return {
            "ok": False,
            "error": (
                "Roles and permissions are set up, but I couldn't publish the "
                f"panel message in #{verify_channel.name}. Check that I can "
                "send messages and embeds there, then run setup again."
            ),
        }

    save_config(guild.id, panel_message_id=panel_message.id)

    return {
        "ok": True,
        "unverified_role": u_role,
        "verified_role": v_role,
        "channel": verify_channel,
        "panel_message": panel_message,
        "failures": failures,
        "max_attempts": resolved_max_attempts,
        "timeout_seconds": resolved_timeout_seconds,
        "existing_members": existing_members_result,
    }


async def run_disable(bot: commands.Bot, guild: discord.Guild) -> dict:
    """Safely disables verification: stops gating new members, lifts
    the channel lockdown, and turns off the panel button - without
    deleting the roles or channel, so /verify setup (or the dashboard
    setup action) can re-enable with the same configuration later.
    Returns {"ok": True, "already_disabled": bool, "failures": int}."""
    config = get_config(guild.id)

    if not config or not config["enabled"]:
        return {"ok": True, "already_disabled": True, "failures": 0}

    save_config(guild.id, enabled=0)

    failures = 0
    role = guild.get_role(config["unverified_role_id"])

    if role is not None:
        failures = await lift_lockdown(guild, role)

    if config["channel_id"] and config["panel_message_id"]:
        channel = guild.get_channel(config["channel_id"])

        if channel is not None:
            try:
                message = await channel.fetch_message(config["panel_message_id"])
                if message.author.id == bot.user.id:
                    await message.edit(embed=disabled_panel_embed(guild), view=None)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

    return {"ok": True, "already_disabled": False, "failures": failures}


async def run_reset(guild: discord.Guild, member: discord.Member) -> dict:
    """Strips a member's verification state: clears their attempt/lock
    history and verification log entry, removes Verified, and - if the
    system is currently enabled - re-adds Unverified so they have to
    pass the CAPTCHA again. Returns {"ok": False, "error": str} or
    {"ok": True, "changed": [str, ...]}."""
    config = get_config(guild.id)

    if not config:
        return {"ok": False, "error": "Verification hasn't been set up on this server yet."}

    reset_attempts(guild.id, member.id)
    clear_log(guild.id, member.id)

    unverified_role = guild.get_role(config["unverified_role_id"])
    verified_role = guild.get_role(config["verified_role_id"])

    changed = []

    try:
        if verified_role and verified_role in member.roles:
            await member.remove_roles(verified_role, reason=f"Verification reset ({member})")
            changed.append(f"removed {verified_role.name}")

        if config["enabled"] and unverified_role and unverified_role not in member.roles:
            await member.add_roles(unverified_role, reason=f"Verification reset ({member})")
            changed.append(f"added {unverified_role.name}")

    except discord.Forbidden:
        return {"ok": False, "error": "I don't have permission to change that member's roles. Check my role position and permissions."}
    except discord.HTTPException:
        return {"ok": False, "error": "Discord rejected the role update. Please try again."}

    return {"ok": True, "changed": changed}


# ================================================================
# EMBEDS
# ================================================================

def panel_embed(guild: discord.Guild) -> discord.Embed:
    embed = discord.Embed(
        title=PANEL_EMBED_TITLE,
        description=(
            "Welcome! Before you can see the rest of **"
            f"{guild.name}**, please verify that you're a real person.\n\n"
            "Click **Verify** below. You'll be asked a short math "
            "question - get it right and you're in."
        ),
        color=COLOR
    )
    embed.set_footer(text="Vexor Verification")
    return embed


def disabled_panel_embed(guild: discord.Guild) -> discord.Embed:
    embed = discord.Embed(
        title=PANEL_EMBED_TITLE,
        description="Verification is currently turned off on this server.",
        color=WARNING
    )
    embed.set_footer(text="Vexor Verification")
    return embed


def config_embed(guild: discord.Guild, config: sqlite3.Row) -> discord.Embed:
    embed = discord.Embed(
        title="🔒 Verification Configuration",
        color=COLOR if config and config["enabled"] else WARNING
    )

    if config is None:
        embed.description = "Verification has never been set up on this server. Run `/verify setup`."
        return embed

    unverified_role = guild.get_role(config["unverified_role_id"]) if config["unverified_role_id"] else None
    verified_role = guild.get_role(config["verified_role_id"]) if config["verified_role_id"] else None
    channel = guild.get_channel(config["channel_id"]) if config["channel_id"] else None

    embed.add_field(
        name="Status",
        value="🟢 Enabled" if config["enabled"] else "🔴 Disabled",
        inline=True
    )
    embed.add_field(
        name="Verified members",
        value=str(count_verified(guild.id)),
        inline=True
    )
    embed.add_field(name="\u200b", value="\u200b", inline=True)

    embed.add_field(
        name="Unverified role",
        value=unverified_role.mention if unverified_role else "⚠️ Missing - re-run `/verify setup`",
        inline=True
    )
    embed.add_field(
        name="Verified role",
        value=verified_role.mention if verified_role else "⚠️ Missing - re-run `/verify setup`",
        inline=True
    )
    embed.add_field(name="\u200b", value="\u200b", inline=True)

    embed.add_field(
        name="Verification channel",
        value=channel.mention if channel else "⚠️ Missing - re-run `/verify setup`",
        inline=True
    )
    embed.add_field(
        name="Max attempts",
        value=str(config["max_attempts"]),
        inline=True
    )
    embed.add_field(
        name="Timeout",
        value=f"{config['timeout_seconds']}s",
        inline=True
    )

    if config["channel_id"] and config["panel_message_id"]:
        embed.add_field(
            name="Panel",
            value=f"https://discord.com/channels/{guild.id}/{config['channel_id']}/{config['panel_message_id']}",
            inline=False
        )

    embed.set_footer(text="Vexor Verification")
    return embed


# ================================================================
# MODAL
# ================================================================

class CaptchaModal(discord.ui.Modal, title="Server Verification"):

    def __init__(self, question: str):
        super().__init__(timeout=600)

        self.answer_input = discord.ui.TextInput(
            label=question,
            placeholder="Type the answer...",
            min_length=1,
            max_length=10,
            required=True
        )
        self.add_item(self.answer_input)

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild

        if guild is None:
            await interaction.response.send_message(
                "Please verify from inside the server.",
                ephemeral=True
            )
            return

        config = get_config(guild.id)

        if not config or not config["enabled"]:
            await interaction.response.send_message(
                "Verification isn't enabled on this server right now.",
                ephemeral=True
            )
            return

        # Only ever the interacting member's own pending question is
        # looked up and consumed here - interaction.user.id, never
        # anything the client could supply - so one member's modal
        # submission can never verify (or interfere with) anyone else.
        pending = pop_pending(guild.id, interaction.user.id)

        if pending is None:
            await interaction.response.send_message(
                "This verification question has expired. Please press "
                "**Verify** again to get a new one.",
                ephemeral=True
            )
            return

        if datetime.fromisoformat(pending["expires_at"]) < datetime.now(timezone.utc):
            await interaction.response.send_message(
                "That question timed out. Please press **Verify** again "
                "for a new one.",
                ephemeral=True
            )
            return

        unverified_role = guild.get_role(config["unverified_role_id"])
        verified_role = guild.get_role(config["verified_role_id"])

        if verified_role is None or unverified_role is None:
            await interaction.response.send_message(
                "Verification is misconfigured (a role is missing). "
                "Please contact a server admin.",
                ephemeral=True
            )
            log.warning(
                "Guild %s: verify roles missing at submit time (unverified=%s, verified=%s).",
                guild.id, config["unverified_role_id"], config["verified_role_id"]
            )
            return

        member = guild.get_member(interaction.user.id) or interaction.user

        if isinstance(member, discord.Member) and verified_role in member.roles:
            await interaction.response.send_message(
                "You're already verified!",
                ephemeral=True
            )
            return

        submitted = parse_answer(str(self.answer_input.value))

        if submitted is not None and submitted == pending["answer"]:
            reset_attempts(guild.id, interaction.user.id)
            log_verified(guild.id, interaction.user.id)

            try:
                if isinstance(member, discord.Member):
                    if unverified_role in member.roles:
                        await member.remove_roles(unverified_role, reason="Passed verification")
                    await member.add_roles(verified_role, reason="Passed verification")

            except discord.Forbidden:
                await interaction.response.send_message(
                    "You answered correctly, but I don't have permission to "
                    "update your roles. Please contact a server admin.",
                    ephemeral=True
                )
                log.error(
                    "Guild %s: Forbidden updating roles for %s after a correct answer.",
                    guild.id, interaction.user.id
                )
                return

            except discord.HTTPException:
                await interaction.response.send_message(
                    "You answered correctly, but Discord rejected the role "
                    "update. Please try again or contact a server admin.",
                    ephemeral=True
                )
                return

            await interaction.response.send_message(
                "✅ **Correct!** You're now verified - welcome to the server!",
                ephemeral=True
            )
            return

        # Wrong answer.
        max_attempts = config["max_attempts"]
        timeout_seconds = config["timeout_seconds"]

        state = register_failed_attempt(
            guild.id, interaction.user.id, max_attempts, timeout_seconds
        )

        locked_for = seconds_until_unlocked(state)

        if locked_for > 0:
            await interaction.response.send_message(
                f"❌ Incorrect. You've used all {max_attempts} attempts - "
                f"please wait **{locked_for}s** before trying again.",
                ephemeral=True
            )
            return

        remaining = max(0, max_attempts - state["attempts"])

        await interaction.response.send_message(
            f"❌ Incorrect. **{remaining}** attempt(s) remaining - press "
            "**Verify** again for a new question.",
            ephemeral=True
        )


# ================================================================
# PERSISTENT PANEL VIEW
# ================================================================

class VerifyPanelView(discord.ui.View):
    """Registered once per bot process in Verify.cog_load(), with
    timeout=None and a fixed custom_id, so the button keeps answering
    on every panel message that was ever sent, across restarts."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Verify",
        emoji="✅",
        style=discord.ButtonStyle.success,
        custom_id=PANEL_BUTTON_CUSTOM_ID
    )
    async def verify_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild

        if guild is None:
            await interaction.response.send_message(
                "Please verify from inside the server.",
                ephemeral=True
            )
            return

        config = get_config(guild.id)

        if not config or not config["enabled"]:
            await interaction.response.send_message(
                "Verification isn't enabled on this server right now.",
                ephemeral=True
            )
            return

        unverified_role = guild.get_role(config["unverified_role_id"])
        verified_role = guild.get_role(config["verified_role_id"])

        if verified_role is None or unverified_role is None:
            await interaction.response.send_message(
                "Verification is misconfigured (a role is missing). "
                "Please ask a server admin to run `/verify setup` again.",
                ephemeral=True
            )
            return

        # Only ever interaction.user - the member who clicked this
        # specific button - is looked up or challenged below. There is
        # no parameter or code path anywhere in this view or the modal
        # through which a member could trigger or affect someone
        # else's verification.
        member = guild.get_member(interaction.user.id) or interaction.user

        if isinstance(member, discord.Member) and verified_role in member.roles:
            await interaction.response.send_message(
                "You're already verified!",
                ephemeral=True
            )
            return

        state = get_attempt_state(guild.id, interaction.user.id)
        locked_for = seconds_until_unlocked(state)

        if locked_for > 0:
            await interaction.response.send_message(
                f"You're temporarily locked out after too many failed "
                f"attempts. Try again in **{locked_for}s**.",
                ephemeral=True
            )
            return

        question, answer = generate_captcha()

        store_pending(
            guild.id,
            interaction.user.id,
            question,
            answer,
            config["timeout_seconds"]
        )

        await interaction.response.send_modal(CaptchaModal(question))


# ================================================================
# COG
# ================================================================

class Verify(commands.GroupCog, group_name="verify"):
    """/verify setup | disable | config | reset"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        # Re-registers the persistent button so it keeps responding on
        # every panel message ever sent, even after a restart.
        self.bot.add_view(VerifyPanelView())

    # ------------------------------------------------------------
    # AUTOMATIC UNVERIFIED ROLE ON JOIN
    # ------------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return

        config = get_config(member.guild.id)

        if not config or not config["enabled"]:
            return

        role = member.guild.get_role(config["unverified_role_id"])

        if role is None:
            log.warning(
                "Guild %s: Unverified role missing on member join; "
                "run /verify setup again.", member.guild.id
            )
            return

        me = member.guild.me
        if me is None or not me.guild_permissions.manage_roles or role >= me.top_role:
            log.warning(
                "Guild %s: can't assign Unverified role to new member "
                "(missing permission or role hierarchy problem).",
                member.guild.id
            )
            return

        try:
            await member.add_roles(role, reason="New member - pending verification")
        except discord.HTTPException:
            log.exception(
                "Guild %s: failed to add Unverified role to %s.",
                member.guild.id, member.id
            )

    # ------------------------------------------------------------
    # KEEP NEW CHANNELS LOCKED DOWN TOO
    # ------------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        guild = channel.guild
        config = get_config(guild.id)

        if not config or not config["enabled"]:
            return

        if channel.id == config["channel_id"]:
            return

        role = guild.get_role(config["unverified_role_id"])

        if role is None:
            return

        try:
            await channel.set_permissions(
                role,
                overwrite=deny_overwrite_for(channel, role),
                reason=SETUP_REASON
            )
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------
    # /verify setup
    # ------------------------------------------------------------

    @app_commands.command(
        name="setup",
        description="Set up (or re-apply) Vexor's CAPTCHA verification system."
    )
    @app_commands.describe(
        channel="Verification channel to use (created automatically if omitted).",
        unverified_role="Role to use for unverified members (created automatically if omitted).",
        verified_role="Role to use for verified members (created automatically if omitted).",
        max_attempts="CAPTCHA attempts allowed before a timeout (default 3).",
        timeout_seconds="Seconds to answer, and to wait after failing out (default 60).",
        restrict_existing_members="Also give EVERY current member Unverified first, so the whole server must verify (default: off)."
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.checks.bot_has_permissions(manage_roles=True, manage_channels=True)
    async def setup_command(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        unverified_role: Optional[discord.Role] = None,
        verified_role: Optional[discord.Role] = None,
        max_attempts: Optional[app_commands.Range[int, 1, 10]] = None,
        timeout_seconds: Optional[app_commands.Range[int, 10, 3600]] = None,
        restrict_existing_members: Optional[bool] = False,
    ):
        await interaction.response.defer(ephemeral=True)

        result = await run_setup(
            self.bot,
            interaction.guild,
            channel=channel,
            unverified_role=unverified_role,
            verified_role=verified_role,
            max_attempts=max_attempts,
            timeout_seconds=timeout_seconds,
            restrict_existing_members=bool(restrict_existing_members),
        )

        if not result["ok"]:
            await interaction.followup.send(result["error"], ephemeral=True)
            return

        summary = (
            "✅ **Verification is set up.**\n\n"
            f"Unverified role: {result['unverified_role'].mention}\n"
            f"Verified role: {result['verified_role'].mention}\n"
            f"Verification channel: {result['channel'].mention}\n"
            f"Max attempts: **{result['max_attempts']}**\n"
            f"Timeout: **{result['timeout_seconds']}s**"
        )

        if result["existing_members"]:
            em = result["existing_members"]
            summary += (
                f"\n\nExisting members: gave Unverified to **{em['added']}**, "
                f"skipped **{em['skipped']}** (already verified/unverified or a bot)."
            )
            if em["failures"]:
                summary += f" {em['failures']} member(s) couldn't be updated (likely missing permissions)."

        if result["failures"]:
            summary += (
                f"\n\n⚠️ {result['failures']} channel(s) couldn't be locked "
                "down (likely missing permissions there). Verification "
                "still works, but double-check those channels manually."
            )

        await interaction.followup.send(summary, ephemeral=True)

    # ------------------------------------------------------------
    # /verify disable
    # ------------------------------------------------------------

    @app_commands.command(
        name="disable",
        description="Safely disable Vexor's verification system."
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def disable_command(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        result = await run_disable(self.bot, interaction.guild)

        if result["already_disabled"]:
            await interaction.followup.send(
                "Verification is already disabled.",
                ephemeral=True
            )
            return

        reply = (
            "✅ Verification has been disabled. New members will no "
            "longer be restricted, and the panel button has been turned "
            "off.\n\nRoles and the verification channel were **not** "
            "deleted - running `/verify setup` again re-enables the "
            "system with the same configuration."
        )

        if result["failures"]:
            reply += (
                f"\n\n⚠️ {result['failures']} channel(s) couldn't be "
                "unlocked automatically (likely missing permissions there)."
            )

        await interaction.followup.send(reply, ephemeral=True)

    # ------------------------------------------------------------
    # /verify config
    # ------------------------------------------------------------

    @app_commands.command(
        name="config",
        description="Show the current verification configuration."
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def config_command(self, interaction: discord.Interaction):
        config = get_config(interaction.guild.id)

        await interaction.response.send_message(
            embed=config_embed(interaction.guild, config),
            ephemeral=True
        )

    # ------------------------------------------------------------
    # /verify reset
    # ------------------------------------------------------------

    @app_commands.command(
        name="reset",
        description="Reset a member's verification so they must verify again."
    )
    @app_commands.describe(member="The member to reset.")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def reset_command(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True)

        result = await run_reset(interaction.guild, member)

        if not result["ok"]:
            await interaction.followup.send(result["error"], ephemeral=True)
            return

        detail = f" ({', '.join(result['changed'])})" if result["changed"] else ""

        await interaction.followup.send(
            f"✅ Verification reset for {member.mention}{detail}. "
            "They'll need to pass the CAPTCHA again.",
            ephemeral=True
        )


async def setup(bot: commands.Bot):
    try:
        initialize_database()
        await bot.add_cog(Verify(bot))

    except Exception:
        log.exception(
            "VERIFY FAILED TO LOAD - CAPTCHA verification is unavailable."
        )
        raise

    log.info("Verify (CAPTCHA verification) extension loaded.")
