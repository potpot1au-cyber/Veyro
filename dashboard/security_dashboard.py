# dashboard/security_dashboard.py
#
# Dashboard-only Honeypot + Quarantine & Appeals system for Vexor.
#
# This is intentionally NOT a commands/*.py extension: Vexor's extension
# loader (main.py) auto-loads every file dropped into commands/ as a cog and
# registers whatever slash/prefix commands it defines. This module must never
# expose a command, so it lives under dashboard/ instead and is imported
# directly by dashboard/server.py and wired up once from main.py at startup
# for its persistent views (buttons that must keep working after a restart).
#
# It is fully independent from the legacy commands/quarantine.py:
#   - Separate SQLite database file (vexor_security_dashboard.db)
#   - Separate honeypot channel/config (never touches config.honeypot_channel_id)
#   - Separate quarantine role/channels/config
# The legacy /quarantine slash commands keep working exactly as before and
# are untouched by this file.

import json
import sqlite3
import logging
from pathlib import Path
from datetime import datetime, timezone

import discord

log = logging.getLogger("Vexor.Dashboard.Security")

DB_PATH = Path(__file__).resolve().parent.parent / "vexor_security_dashboard.db"

HONEYPOT_CHANNEL_NAME = "honeypot-trap"
QUARANTINE_CHANNEL_NAME = "quarantine"
QUARANTINE_APPEAL_CHANNEL_NAME = "quarantine-appeal"
QUARANTINE_ROLE_NAME = "Quarantined"

BRAND = "Vexor Security Dashboard"

# ============================================================
# 20 distinct honeypot notice variants.
# Professional headings, emoji, clear spacing, no numbered lists.
# One is chosen at random whenever the honeypot panel is (re)posted,
# so repeated setups don't always show the same wording.
# ============================================================

HONEYPOT_MESSAGES = [
    (
        "⛔ RESTRICTED CHANNEL",
        "Do not send messages in this channel.\n\nThis area is restricted."
    ),
    (
        "⛔ RESTRICTED CHANNEL",
        "**Access Notice**\n\nThis channel is monitored and restricted.\n"
        "Posting here is not permitted."
    ),
    (
        "🚫 ACCESS RESTRICTED",
        "This channel is off-limits to regular members.\n\n"
        "Please do not interact with it."
    ),
    (
        "⚠️ SECURITY ZONE",
        "**Notice**\n\nThis is a restricted security zone.\n"
        "Sending a message here will be logged."
    ),
    (
        "⛔ DO NOT ENTER",
        "This space is reserved for administrative use only.\n\n"
        "Members should not post here."
    ),
    (
        "🔒 RESTRICTED AREA",
        "**Important**\n\nThis channel is locked for normal use.\n"
        "Activity here is tracked for security purposes."
    ),
    (
        "⛔ NO ACCESS",
        "You have reached a restricted channel.\n\n"
        "Please leave this area untouched."
    ),
    (
        "🛑 STOP — RESTRICTED",
        "**Restricted Channel Notice**\n\nThis channel is not intended for "
        "general use. Please disregard and move on."
    ),
    (
        "⚠️ MONITORED CHANNEL",
        "This channel exists for security monitoring.\n\n"
        "Do not send messages here under any circumstance."
    ),
    (
        "⛔ RESTRICTED — STAFF ONLY",
        "**Staff Use Only**\n\nThis channel is reserved for staff.\n"
        "Regular members should not interact with it."
    ),
    (
        "🚫 PROTECTED CHANNEL",
        "This is a protected channel.\n\n"
        "Posting is disabled for the general membership."
    ),
    (
        "⛔ RESTRICTED SECTION",
        "**Notice to Members**\n\nThis section of the server is restricted.\n"
        "Please do not attempt to use it."
    ),
    (
        "🔐 SECURE CHANNEL",
        "This channel is part of the server's security configuration.\n\n"
        "Do not send messages here."
    ),
    (
        "⚠️ RESTRICTED — DO NOT USE",
        "**Attention**\n\nThis channel is restricted and should not be used.\n"
        "Any activity here is reviewed by staff."
    ),
    (
        "⛔ OFF LIMITS",
        "This channel is off limits to members.\n\n"
        "Please refrain from posting here."
    ),
    (
        "🛡️ SECURITY RESERVED",
        "**Reserved Channel**\n\nThis channel is reserved for Vexor's "
        "security systems. Please do not send messages here."
    ),
    (
        "⛔ RESTRICTED CHANNEL",
        "**Do Not Post Here**\n\nThis channel has been marked restricted "
        "by server staff."
    ),
    (
        "🚫 NO ENTRY",
        "This channel is not available for general use.\n\n"
        "Messages sent here will be reviewed."
    ),
    (
        "⚠️ RESTRICTED — NOTICE",
        "**Server Notice**\n\nThis channel is restricted.\n"
        "Interacting with it is against server rules."
    ),
    (
        "⛔ RESTRICTED CHANNEL",
        "**Final Notice**\n\nThis area is restricted.\n"
        "Do not send messages in this channel."
    ),
]


# ============================================================
# DATABASE
# ============================================================

def db_connect():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    return db


def initialize_database():
    with db_connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS hp_config (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0,
                honeypot_channel_id INTEGER,
                log_channel_id INTEGER
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS hp_detections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                interaction_type TEXT NOT NULL,
                detected_at TEXT NOT NULL
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS qd_config (
                guild_id INTEGER PRIMARY KEY,
                role_id INTEGER,
                quarantine_channel_id INTEGER,
                appeal_channel_id INTEGER,
                review_channel_id INTEGER
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS qd_members (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                saved_roles TEXT NOT NULL,
                reason TEXT NOT NULL,
                moderator_id INTEGER,
                moderator_name TEXT,
                quarantined_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS qd_appeals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                quarantine_reason TEXT NOT NULL,
                explanation TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                decided_by_id INTEGER,
                decided_by_name TEXT,
                decided_at TEXT,
                review_message_id INTEGER
            )
        """)


# ============================================================
# HONEYPOT CONFIG
# ============================================================

def hp_get_config(guild_id):
    with db_connect() as db:
        return db.execute(
            "SELECT * FROM hp_config WHERE guild_id = ?", (guild_id,)
        ).fetchone()


def hp_save_config(guild_id, **values):
    current = hp_get_config(guild_id)
    fields = ("enabled", "honeypot_channel_id", "log_channel_id")
    data = {
        f: values.get(f, (current[f] if current else (0 if f == "enabled" else None)))
        for f in fields
    }
    with db_connect() as db:
        db.execute("""
            INSERT OR REPLACE INTO hp_config
                (guild_id, enabled, honeypot_channel_id, log_channel_id)
            VALUES (?, ?, ?, ?)
        """, (guild_id, int(bool(data["enabled"])), data["honeypot_channel_id"], data["log_channel_id"]))


def hp_record_detection(guild_id, user_id, username, interaction_type):
    with db_connect() as db:
        db.execute("""
            INSERT INTO hp_detections (guild_id, user_id, username, interaction_type, detected_at)
            VALUES (?, ?, ?, ?, ?)
        """, (guild_id, user_id, username, interaction_type, datetime.now(timezone.utc).isoformat()))


def hp_history(guild_id, limit=100):
    with db_connect() as db:
        return db.execute("""
            SELECT * FROM hp_detections WHERE guild_id = ?
            ORDER BY id DESC LIMIT ?
        """, (guild_id, limit)).fetchall()


def hp_detection_count(guild_id):
    with db_connect() as db:
        row = db.execute(
            "SELECT COUNT(*) AS n FROM hp_detections WHERE guild_id = ?", (guild_id,)
        ).fetchone()
    return row["n"]


# ============================================================
# QUARANTINE CONFIG
# ============================================================

def qd_get_config(guild_id):
    with db_connect() as db:
        return db.execute(
            "SELECT * FROM qd_config WHERE guild_id = ?", (guild_id,)
        ).fetchone()


def qd_save_config(guild_id, **values):
    current = qd_get_config(guild_id)
    fields = ("role_id", "quarantine_channel_id", "appeal_channel_id", "review_channel_id")
    data = {f: values.get(f, current[f] if current else None) for f in fields}
    with db_connect() as db:
        db.execute("""
            INSERT OR REPLACE INTO qd_config
                (guild_id, role_id, quarantine_channel_id, appeal_channel_id, review_channel_id)
            VALUES (?, ?, ?, ?, ?)
        """, (guild_id, data["role_id"], data["quarantine_channel_id"],
              data["appeal_channel_id"], data["review_channel_id"]))


def qd_get_record(guild_id, user_id):
    with db_connect() as db:
        return db.execute(
            "SELECT * FROM qd_members WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id)
        ).fetchone()


def qd_active_members(guild_id):
    with db_connect() as db:
        return db.execute(
            "SELECT * FROM qd_members WHERE guild_id = ? ORDER BY quarantined_at DESC",
            (guild_id,)
        ).fetchall()


def qd_save_record(guild_id, user_id, saved_roles, reason, moderator_id, moderator_name):
    with db_connect() as db:
        db.execute("""
            INSERT OR REPLACE INTO qd_members
                (guild_id, user_id, saved_roles, reason, moderator_id, moderator_name, quarantined_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (guild_id, user_id, json.dumps(saved_roles), reason, moderator_id, moderator_name,
              datetime.now(timezone.utc).isoformat()))


def qd_delete_record(guild_id, user_id):
    with db_connect() as db:
        db.execute(
            "DELETE FROM qd_members WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id)
        )


def qd_history(guild_id, limit=100):
    """History here means the appeals table (decided appeals) plus is used
    alongside hp_history for an overall activity log; current quarantines
    are qd_active_members."""
    with db_connect() as db:
        return db.execute("""
            SELECT * FROM qd_appeals WHERE guild_id = ? AND status != 'pending'
            ORDER BY decided_at DESC LIMIT ?
        """, (guild_id, limit)).fetchall()


# ============================================================
# APPEALS
# ============================================================

def qd_create_appeal(guild_id, user_id, username, quarantine_reason, explanation):
    with db_connect() as db:
        existing = db.execute("""
            SELECT id FROM qd_appeals
            WHERE guild_id = ? AND user_id = ? AND status = 'pending'
            ORDER BY id DESC LIMIT 1
        """, (guild_id, user_id)).fetchone()

        if existing:
            return existing["id"], False

        cursor = db.execute("""
            INSERT INTO qd_appeals
                (guild_id, user_id, username, quarantine_reason, explanation, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """, (guild_id, user_id, username, quarantine_reason, explanation,
              datetime.now(timezone.utc).isoformat()))

        return cursor.lastrowid, True


def qd_get_appeal(appeal_id):
    with db_connect() as db:
        return db.execute("SELECT * FROM qd_appeals WHERE id = ?", (appeal_id,)).fetchone()


def qd_pending_appeals(guild_id):
    with db_connect() as db:
        return db.execute("""
            SELECT * FROM qd_appeals WHERE guild_id = ? AND status = 'pending'
            ORDER BY id ASC
        """, (guild_id,)).fetchall()


def qd_appeals_by_status(guild_id, status, limit=100):
    with db_connect() as db:
        return db.execute("""
            SELECT * FROM qd_appeals WHERE guild_id = ? AND status = ?
            ORDER BY id DESC LIMIT ?
        """, (guild_id, status, limit)).fetchall()


def qd_decide_appeal(appeal_id, status, moderator_id, moderator_name):
    """status is 'accepted' or 'declined'. Only applies if still pending,
    which prevents a double-click / race from double-processing one appeal."""
    with db_connect() as db:
        cursor = db.execute("""
            UPDATE qd_appeals
            SET status = ?, decided_by_id = ?, decided_by_name = ?, decided_at = ?
            WHERE id = ? AND status = 'pending'
        """, (status, moderator_id, moderator_name, datetime.now(timezone.utc).isoformat(), appeal_id))
        return cursor.rowcount == 1


def qd_save_review_message(appeal_id, message_id):
    with db_connect() as db:
        db.execute(
            "UPDATE qd_appeals SET review_message_id = ? WHERE id = ?",
            (message_id, appeal_id)
        )


# ============================================================
# CHANNEL / ROLE HELPERS
# ============================================================

async def ensure_honeypot_channel(guild):
    channel = discord.utils.get(guild.text_channels, name=HONEYPOT_CHANNEL_NAME)
    if channel:
        return channel

    # IMPORTANT: send_messages must stay True (or unset) for @everyone here.
    # The notice embed tells people not to post - that's a warning, not a
    # permission lock. If @everyone is denied send_messages, Discord turns
    # this into a "threads only" channel for anyone without Manage Channel,
    # so a real intruder can only reply inside a thread - and a thread's
    # message.channel.id is the THREAD's id, not this channel's id, which
    # breaks detection. Leaving send_messages alone keeps it a normal text
    # channel where a triggering message is directly detectable.
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True, read_message_history=True
        )
    }
    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            embed_links=True, manage_messages=True
        )

    return await guild.create_text_channel(
        HONEYPOT_CHANNEL_NAME,
        overwrites=overwrites,
        reason="Vexor dashboard: honeypot setup"
    )


async def ensure_quarantine_role(guild):
    role = discord.utils.get(guild.roles, name=QUARANTINE_ROLE_NAME)
    if role:
        return role
    return await guild.create_role(
        name=QUARANTINE_ROLE_NAME,
        reason="Vexor dashboard: quarantine setup"
    )


def _quarantine_overwrites(guild, quarantine_role):
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        quarantine_role: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, embed_links=True
        ),
    }
    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            embed_links=True, manage_messages=True
        )
    return overwrites


async def ensure_quarantine_channel(guild, quarantine_role):
    channel = discord.utils.get(guild.text_channels, name=QUARANTINE_CHANNEL_NAME)
    if channel:
        return channel
    return await guild.create_text_channel(
        QUARANTINE_CHANNEL_NAME,
        overwrites=_quarantine_overwrites(guild, quarantine_role),
        reason="Vexor dashboard: quarantine setup"
    )


async def ensure_appeal_channel(guild, quarantine_role):
    channel = discord.utils.get(guild.text_channels, name=QUARANTINE_APPEAL_CHANNEL_NAME)
    if channel:
        return channel
    return await guild.create_text_channel(
        QUARANTINE_APPEAL_CHANNEL_NAME,
        overwrites=_quarantine_overwrites(guild, quarantine_role),
        reason="Vexor dashboard: quarantine setup"
    )


async def apply_quarantine_role_restrictions(guild, quarantine_role, quarantine_channel, appeal_channel):
    """Deny the quarantine role access to every other channel in the server,
    while making sure it can access the quarantine + appeal channels."""
    for channel in guild.channels:
        if channel.id in (quarantine_channel.id, appeal_channel.id):
            continue
        try:
            overwrite = channel.overwrites_for(quarantine_role)
            overwrite.view_channel = False
            await channel.set_permissions(
                quarantine_role, overwrite=overwrite,
                reason="Vexor dashboard: quarantine role restriction"
            )
        except discord.Forbidden:
            log.warning("Missing permission to restrict channel %s for quarantine role.", channel.id)
        except discord.HTTPException:
            log.exception("Failed to restrict channel %s for quarantine role.", channel.id)


# ============================================================
# QUARANTINE / RESTORE LOGIC (manual only — never automatic)
# ============================================================

async def quarantine_member(member, reason, moderator):
    guild = member.guild
    config = qd_get_config(guild.id)

    if not config or not config["role_id"]:
        return False, "Quarantine has not been set up on the dashboard yet."

    role = guild.get_role(config["role_id"])
    if role is None:
        return False, "The quarantined role no longer exists. Re-run setup on the dashboard."

    if member.id == guild.owner_id:
        return False, "The server owner cannot be quarantined."

    if member.bot:
        return False, "Bots cannot be quarantined."

    if guild.me and member.top_role >= guild.me.top_role:
        return False, "I cannot manage this member's highest role."

    if qd_get_record(guild.id, member.id):
        return False, "This member is already quarantined."

    saved_role_ids = [
        r.id for r in member.roles
        if not r.is_default() and not r.managed and r != role
        and (not guild.me or r < guild.me.top_role)
    ]

    qd_save_record(
        guild.id, member.id, saved_role_ids, reason,
        moderator.id if moderator else None,
        str(moderator) if moderator else "Dashboard"
    )

    try:
        await member.add_roles(role, reason=f"Vexor dashboard quarantine: {reason}")

        roles_to_remove = [
            r for r in member.roles
            if not r.is_default() and not r.managed and r != role
            and (not guild.me or r < guild.me.top_role)
        ]
        if roles_to_remove:
            await member.remove_roles(*roles_to_remove, reason="Vexor dashboard quarantine")

    except discord.HTTPException:
        return False, "Discord rejected a role change. The record was still saved for staff review."

    return True, "Member quarantined."


async def restore_member(guild, user_id, bot=None):
    record = qd_get_record(guild.id, user_id)
    if not record:
        return False, "No active quarantine record was found for that member."

    member = guild.get_member(user_id)
    if member is None and bot is not None:
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            member = None

    config = qd_get_config(guild.id)
    role = guild.get_role(config["role_id"]) if config else None

    if member is not None:
        saved_role_ids = json.loads(record["saved_roles"])
        roles_to_restore = []
        for rid in saved_role_ids:
            r = guild.get_role(rid)
            if r is None or r.is_default() or r.managed:
                continue
            if guild.me and r >= guild.me.top_role:
                continue
            if r not in member.roles:
                roles_to_restore.append(r)

        try:
            if roles_to_restore:
                await member.add_roles(*roles_to_restore, reason="Vexor dashboard: quarantine released")
            if role and role in member.roles:
                await member.remove_roles(role, reason="Vexor dashboard: quarantine released")
        except discord.HTTPException:
            return False, "Discord rejected a role change. Check my role position and permissions."

    qd_delete_record(guild.id, user_id)
    return True, "Member released from quarantine."


# ============================================================
# EMBEDS
# ============================================================

def honeypot_detection_embed(guild, member_or_user, interaction_type):
    embed = discord.Embed(
        title="🕵️ Honeypot Triggered",
        color=discord.Color.red(),
        timestamp=datetime.now(timezone.utc)
    )
    embed.add_field(name="User", value=f"{member_or_user} (`{member_or_user.id}`)", inline=False)
    embed.add_field(name="Interaction", value=interaction_type, inline=True)
    embed.set_footer(text=BRAND)
    if hasattr(member_or_user, "display_avatar"):
        embed.set_thumbnail(url=member_or_user.display_avatar.url)
    return embed


def appeal_review_embed(guild, appeal):
    member = guild.get_member(appeal["user_id"])
    embed = discord.Embed(
        title=f"📨 Unquarantine Appeal #{appeal['id']}",
        description=appeal["explanation"][:4000],
        color=discord.Color.orange(),
        timestamp=datetime.fromisoformat(appeal["created_at"])
    )
    embed.add_field(
        name="Applicant",
        value=f"{appeal['username']}\n`{appeal['user_id']}`" + ("" if member else "\n*(no longer in server)*"),
        inline=True
    )
    embed.add_field(name="Quarantine Reason", value=appeal["quarantine_reason"] or "Not recorded", inline=True)
    embed.add_field(name="Status", value=appeal["status"].upper(), inline=True)
    embed.set_footer(text=BRAND)
    return embed


# ============================================================
# PERSISTENT VIEWS (must survive bot restarts)
# ============================================================

class AppealApplyView(discord.ui.View):
    """Posted once in the appeal channel. The button always resolves the
    *current* dashboard config live, so it keeps working even if the admin
    changes the review channel later."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Apply for Unquarantine",
        emoji="📝",
        style=discord.ButtonStyle.primary,
        custom_id="vexor_dash_quarantine_apply"
    )
    async def apply_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild:
            await interaction.response.send_message("Use this button inside the server.", ephemeral=True)
            return

        config = qd_get_config(interaction.guild.id)
        if not config or not config["role_id"]:
            await interaction.response.send_message("Quarantine is not set up on the dashboard.", ephemeral=True)
            return

        role = interaction.guild.get_role(config["role_id"])
        if role is None or role not in interaction.user.roles:
            await interaction.response.send_message("You are not currently quarantined.", ephemeral=True)
            return

        record = qd_get_record(interaction.guild.id, interaction.user.id)
        if record:
            pending = [
                a for a in qd_pending_appeals(interaction.guild.id)
                if a["user_id"] == interaction.user.id
            ]
            if pending:
                await interaction.response.send_message(
                    "You already have a pending appeal. Please wait for staff to review it.",
                    ephemeral=True
                )
                return

        await interaction.response.send_modal(AppealModal())


class AppealModal(discord.ui.Modal, title="Unquarantine Appeal"):
    explanation = discord.ui.TextInput(
        label="Why do you want to be unquarantined?",
        placeholder="Explain your situation...",
        style=discord.TextStyle.paragraph,
        min_length=10,
        max_length=1500,
        required=True
    )

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("Submit this appeal inside the server.", ephemeral=True)
            return

        config = qd_get_config(guild.id)
        if not config or not config["review_channel_id"]:
            await interaction.response.send_message(
                "An appeal review channel has not been selected on the dashboard yet. "
                "Please contact an administrator.",
                ephemeral=True
            )
            return

        record = qd_get_record(guild.id, interaction.user.id)
        reason = record["reason"] if record else "Not recorded"

        appeal_id, created = qd_create_appeal(
            guild.id, interaction.user.id, str(interaction.user), reason, str(self.explanation.value)
        )

        if not created:
            await interaction.response.send_message(
                "You already have a pending appeal. Please wait for staff to review it.",
                ephemeral=True
            )
            return

        review_channel = guild.get_channel(config["review_channel_id"])
        if review_channel is None:
            await interaction.response.send_message(
                "Your appeal was saved, but the review channel no longer exists. Please contact an administrator.",
                ephemeral=True
            )
            return

        appeal = qd_get_appeal(appeal_id)
        try:
            message = await review_channel.send(
                embed=appeal_review_embed(guild, appeal),
                view=AppealReviewView(appeal_id)
            )
            qd_save_review_message(appeal_id, message.id)
        except discord.HTTPException:
            await interaction.response.send_message(
                "Your appeal was saved, but Vexor could not forward it. Please contact an administrator.",
                ephemeral=True
            )
            return

        await interaction.response.send_message(
            "✅ Your appeal has been sent to staff for review.", ephemeral=True
        )


class AppealReviewView(discord.ui.View):
    """Posted per-appeal in the review channel. Rebuilt with the same
    custom_ids on startup (see register_persistent_views) so Accept/Decline
    keep working after a restart."""

    def __init__(self, appeal_id, disabled=False):
        super().__init__(timeout=None)
        self.appeal_id = appeal_id

        accept = discord.ui.Button(
            label="Accept Appeal", emoji="✅", style=discord.ButtonStyle.success,
            custom_id=f"vexor_dash_appeal_accept:{appeal_id}", disabled=disabled
        )
        decline = discord.ui.Button(
            label="Decline Appeal", emoji="❌", style=discord.ButtonStyle.danger,
            custom_id=f"vexor_dash_appeal_decline:{appeal_id}", disabled=disabled
        )
        accept.callback = self._accept
        decline.callback = self._decline
        self.add_item(accept)
        self.add_item(decline)

    def _is_staff(self, member):
        perms = member.guild_permissions
        return perms.administrator or perms.manage_guild or perms.manage_roles

    async def _accept(self, interaction: discord.Interaction):
        await self._decide(interaction, "accepted")

    async def _decline(self, interaction: discord.Interaction):
        await self._decide(interaction, "declined")

    async def _decide(self, interaction: discord.Interaction, status):
        if not interaction.guild or not self._is_staff(interaction.user):
            await interaction.response.send_message("You are not authorized to review appeals.", ephemeral=True)
            return

        appeal = qd_get_appeal(self.appeal_id)
        if not appeal or appeal["status"] != "pending":
            await interaction.response.send_message("This appeal has already been decided.", ephemeral=True)
            return

        if status == "accepted":
            try:
                success, result = await restore_member(interaction.guild, appeal["user_id"])
            except discord.HTTPException:
                success, result = False, "Discord rejected a role change. Check my role permissions."
            if not success:
                await interaction.response.send_message(result, ephemeral=True)
                return

        if not qd_decide_appeal(self.appeal_id, status, interaction.user.id, str(interaction.user)):
            await interaction.response.send_message("This appeal has already been decided.", ephemeral=True)
            return

        updated = qd_get_appeal(self.appeal_id)
        embed = appeal_review_embed(interaction.guild, updated)
        embed.color = discord.Color.green() if status == "accepted" else discord.Color.red()
        embed.add_field(name="Decided by", value=str(interaction.user), inline=False)

        await interaction.response.edit_message(
            embed=embed,
            view=AppealReviewView(self.appeal_id, disabled=True)
        )


def register_persistent_views(bot):
    """Call once at startup (from dashboard.server.start_dashboard). Registers
    the always-on appeal button plus one AppealReviewView per still-pending
    appeal, keyed to its saved message id, so Accept/Decline survive restarts."""
    bot.add_view(AppealApplyView())

    with db_connect() as db:
        rows = db.execute(
            "SELECT id, review_message_id FROM qd_appeals WHERE status = 'pending'"
        ).fetchall()

    for row in rows:
        if row["review_message_id"]:
            bot.add_view(AppealReviewView(row["id"]), message_id=row["review_message_id"])


# ============================================================
# HONEYPOT DETECTION LISTENER
# Deletes the triggering message, quarantines the member (via the
# dashboard's own quarantine system — quarantine_member() below), records
# the detection, and alerts the configured log channel.
# ============================================================

async def handle_honeypot_message(bot, message):
    """Call from a single on_message listener (registered once from
    dashboard.server.start_dashboard so this module stays command-free).
    Detects a monitored interaction in the honeypot channel: deletes the
    message, quarantines the author, records the detection, and alerts
    the configured log channel."""
    if message.author.bot or not message.guild:
        return

    config = hp_get_config(message.guild.id)
    if not config or not config["enabled"]:
        return

    # A message posted inside a thread reports the THREAD's id as
    # message.channel.id, not its parent channel's id. If the honeypot
    # channel ever has threads under it (e.g. "Create Thread" on a
    # threads-only channel), match against the thread's parent too.
    channel = message.channel
    parent_id = getattr(channel, "parent_id", None)

    if channel.id == config["honeypot_channel_id"]:
        interaction_type = "message"
    elif parent_id == config["honeypot_channel_id"]:
        interaction_type = f"message in thread \"{getattr(channel, 'name', 'unknown')}\""
    else:
        return

    hp_record_detection(message.guild.id, message.author.id, str(message.author), interaction_type)

    # Delete the triggering message. Never let a delete failure (missing
    # Manage Messages, message already gone, etc.) block quarantine or logging.
    try:
        await message.delete()
    except discord.HTTPException:
        log.warning("Could not delete honeypot message from %s in %s.", message.author, message.guild)

    # Quarantine the member who triggered it. This is an automated action,
    # so there is no moderator — quarantine_member() records that as "Dashboard".
    action_note = "Not quarantined: author is not a guild member."
    if isinstance(message.author, discord.Member):
        try:
            success, result = await quarantine_member(
                message.author,
                f"Honeypot triggered ({interaction_type})",
                None
            )
            action_note = "Quarantined." if success else f"Not quarantined: {result}"
        except discord.HTTPException:
            action_note = "Not quarantined: Discord rejected the role change."

    if config["log_channel_id"]:
        log_channel = message.guild.get_channel(config["log_channel_id"])
        if log_channel:
            try:
                embed = honeypot_detection_embed(
                    message.guild, message.author, f"Sent a {interaction_type} in the honeypot channel"
                )
                embed.add_field(name="Action", value=action_note, inline=False)
                await log_channel.send(embed=embed)
            except discord.HTTPException:
                log.exception("Failed to send honeypot alert to log channel.")
