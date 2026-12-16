"""
Veyro Security Control Center — Anti-Nuke Protection System
=============================================================

An original, from-scratch server-protection system for Veyro. It watches
Discord's own audit log stream (on_audit_log_entry_create — a single
per-entry gateway event, not manual audit-log polling, which keeps this
module gentle on rate limits) plus a small set of extra listeners, and
reacts automatically when someone performs a destructive action a trusted
admin did not sanction.

Design choices worth calling out:

* Nothing is protected until an admin turns it on. Every one of the 23
  protection modules below starts disabled per server, grouped into five
  categories, each independently configurable (enable/disable, trigger
  threshold, punishment).
* Every module defaults to triggering on the very first matching action
  (threshold_count=1 within threshold_seconds=1) rather than waiting for
  a burst. This is an explicit choice: a single unauthorized channel
  delete, ban, role grant, etc. is punished immediately rather than
  requiring a repeat. Because of this, routine single-action admin work
  (one channel edit, one role rename, etc.) done by anyone who is not
  exempt (owner/ExtraOwner/whitelist) will also be punished — thresholds
  can be widened per-module from the panel (/antinuke panel -> category ->
  Set Threshold) for servers that want burst-only detection back.
* The default punishment is NOT an instant ban. It strips every role the
  bot can manage from the offending account and times it out for an hour.
  That neutralises an attacker immediately (no more manage-roles/
  manage-channels/administrator power, no further actions possible) while
  staying reversible — stripped role ids are saved on the incident record
  so a false positive can be undone with /antinuke restore. Ban/kick/
  timeout-only/roles-only are all available per module or as the server
  default for servers that want the harsher behaviour instead.
* Trust can be granted to individual users AND to roles: a per-server
  ExtraOwner or Whitelist entry can be a specific member, or a role —
  anyone currently holding that role is treated the same way. An
  ExtraOwner role grants every holder full Security Control Center
  access (equal to the server owner) and punishment-exemption; a
  Whitelist role only grants punishment-exemption, not panel access.
  Role membership is checked live against the member's current roles
  each time, so promoting/demoting someone is as simple as adding or
  removing the role in Discord — no antinuke command needed.
* Four levels of trust: the real bot owner (discord.py's own is_owner),
  the Discord server owner, per-server "ExtraOwners" (trusted staff the
  server owner promotes to full Veyro security control without needing
  Administrator — by user or by role), and a plain trusted whitelist
  (exempt from being acted on, but not able to change configuration —
  also by user or by role). All four are exempt from ever being
  punished by this system.
* Deleted channels and roles are recreated where Discord actually allows
  it (name, type, overwrites/permissions, position, voice/forum/stage
  settings). Kicked/banned members, deleted webhooks and deleted emoji/
  sticker image data cannot be restored by Discord's API once gone, so
  those are logged in full detail instead of silently pretending to fix
  them.
* Settings persist in the bot's existing shared SQLite database
  (BOT_DB_PATH / bot_data.sqlite3) alongside the rest of Veyro's data,
  the same file and the same "config" key/value table already used by
  commands/grantrole.py and commands/ranks.py for their own log-channel
  setting.

This file is a single, self-contained commands/*.py extension — Veyro's
loader (main.py) auto-discovers and loads it, and auto-syncs whatever
slash commands it registers. No other file needs to change.
"""

from __future__ import annotations

import os
import time
import asyncio
import logging
import sqlite3
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

logger = logging.getLogger("Vexor.Veyro.AntiNuke")

# ============================================================
# CONFIGURATION / CONSTANTS
# ============================================================

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")

# Veyro's signature purple — used on every embed this module sends so the
# Security Control Center reads as one consistent, original brand instead
# of borrowing another bot's red/black "nuke alert" look.
VEYRO_PURPLE = discord.Color.from_rgb(147, 51, 234)
VEYRO_PURPLE_DIM = discord.Color.from_rgb(91, 33, 145)

BRAND_FOOTER = "Veyro Security Control Center"

TIMEOUT_DURATION = timedelta(hours=1)

PUNISHMENT_LABELS = {
    "strip_and_timeout": "🛡️ Strip Roles + 1h Timeout (recommended)",
    "timeout": "⏱️ Timeout (1h) Only",
    "roles_only": "🧹 Strip Manageable Roles Only",
    "kick": "👢 Kick",
    "ban": "🔨 Ban",
}
PUNISHMENT_ORDER = ["strip_and_timeout", "timeout", "roles_only", "kick", "ban"]

DANGEROUS_PERM_NAMES = (
    "administrator",
    "ban_members",
    "kick_members",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "manage_messages",
    "mention_everyone",
    "manage_expressions",
    "manage_emojis",
    "manage_emojis_and_stickers",
)

SENSITIVE_GUILD_ATTRS = (
    "verification_level",
    "mfa_level",
    "explicit_content_filter",
    "vanity_url_code",
    "owner",
    "afk_channel",
    "system_channel",
    "widget_enabled",
    "widget_channel",
    "name",
)

# ------------------------------------------------------------
# Module registry — 23 protection modules across 5 categories.
#
# Every module defaults to count=1 / seconds=1: the very first matching
# action from a non-exempt actor triggers the configured punishment. This
# was changed from the original burst-threshold defaults (e.g. 3 actions
# in 10s) at the server owner's explicit request, trading the "ignore a
# single legitimate action" false-positive guard for instant response to
# a single unauthorized action. Individual servers can widen any module's
# threshold back up from /antinuke panel -> category -> Set Threshold.
# ------------------------------------------------------------

MODULE_DEFS = {
    "anti_ban":               {"label": "Anti-Ban",                 "count": 1, "seconds": 1},
    "anti_unban":              {"label": "Anti-Unban",               "count": 1, "seconds": 1},
    "anti_kick":               {"label": "Anti-Kick",                "count": 1, "seconds": 1},
    "anti_bot":                {"label": "Anti-Bot",                 "count": 1, "seconds": 1},
    "anti_prune":              {"label": "Anti-Prune",               "count": 1, "seconds": 1},
    "anti_member_role_update": {"label": "Anti-Member Role Update",  "count": 1, "seconds": 1},
    "anti_channel_create":     {"label": "Anti-Channel Create",      "count": 1, "seconds": 1},
    "anti_channel_update":     {"label": "Anti-Channel Update",      "count": 1, "seconds": 1},
    "anti_channel_delete":     {"label": "Anti-Channel Delete",      "count": 1, "seconds": 1},
    "anti_server_update":      {"label": "Anti-Server Update",       "count": 1, "seconds": 1},
    "anti_role_create":        {"label": "Anti-Role Create",         "count": 1, "seconds": 1},
    "anti_role_update":        {"label": "Anti-Role Update",         "count": 1, "seconds": 1},
    "anti_role_delete":        {"label": "Anti-Role Delete",         "count": 1, "seconds": 1},
    "anti_emoji_create":       {"label": "Anti-Emoji Create",        "count": 1, "seconds": 1},
    "anti_emoji_update":       {"label": "Anti-Emoji Update",        "count": 1, "seconds": 1},
    "anti_emoji_delete":       {"label": "Anti-Emoji Delete",        "count": 1, "seconds": 1},
    "anti_sticker_create":     {"label": "Anti-Sticker Create",      "count": 1, "seconds": 1},
    "anti_sticker_update":     {"label": "Anti-Sticker Update",      "count": 1, "seconds": 1},
    "anti_sticker_delete":     {"label": "Anti-Sticker Delete",      "count": 1, "seconds": 1},
    "anti_webhook_create":     {"label": "Anti-Webhook Create",      "count": 1, "seconds": 1},
    "anti_webhook_update":     {"label": "Anti-Webhook Update",      "count": 1, "seconds": 1},
    "anti_webhook_delete":     {"label": "Anti-Webhook Delete",      "count": 1, "seconds": 1},
    "anti_everyone_ping":      {"label": "Anti-Everyone/Here Ping",  "count": 1, "seconds": 1},
}

CATEGORIES = {
    "member":    {"label": "🧑‍🤝‍🧑 Member Protection",
                  "modules": ["anti_ban", "anti_unban", "anti_kick", "anti_bot",
                              "anti_prune", "anti_member_role_update"]},
    "structure": {"label": "🏛️ Server Structure",
                  "modules": ["anti_channel_create", "anti_channel_update",
                              "anti_channel_delete", "anti_server_update"]},
    "roles":     {"label": "🎭 Roles & Permissions",
                  "modules": ["anti_role_create", "anti_role_update", "anti_role_delete"]},
    "assets":    {"label": "🎨 Assets & Branding",
                  "modules": ["anti_emoji_create", "anti_emoji_update", "anti_emoji_delete",
                              "anti_sticker_create", "anti_sticker_update", "anti_sticker_delete"]},
    "comms":     {"label": "📣 Communication & Integrations",
                  "modules": ["anti_webhook_create", "anti_webhook_update", "anti_webhook_delete",
                              "anti_everyone_ping"]},
}

MODULE_TO_CATEGORY = {
    module: cat_key
    for cat_key, cat in CATEGORIES.items()
    for module in cat["modules"]
}

ACTION_TO_MODULE = {
    discord.AuditLogAction.ban: "anti_ban",
    discord.AuditLogAction.unban: "anti_unban",
    discord.AuditLogAction.kick: "anti_kick",
    discord.AuditLogAction.bot_add: "anti_bot",
    discord.AuditLogAction.member_prune: "anti_prune",
    discord.AuditLogAction.member_role_update: "anti_member_role_update",
    discord.AuditLogAction.channel_create: "anti_channel_create",
    discord.AuditLogAction.channel_update: "anti_channel_update",
    discord.AuditLogAction.channel_delete: "anti_channel_delete",
    discord.AuditLogAction.guild_update: "anti_server_update",
    discord.AuditLogAction.role_create: "anti_role_create",
    discord.AuditLogAction.role_update: "anti_role_update",
    discord.AuditLogAction.role_delete: "anti_role_delete",
    discord.AuditLogAction.emoji_create: "anti_emoji_create",
    discord.AuditLogAction.emoji_update: "anti_emoji_update",
    discord.AuditLogAction.emoji_delete: "anti_emoji_delete",
    discord.AuditLogAction.sticker_create: "anti_sticker_create",
    discord.AuditLogAction.sticker_update: "anti_sticker_update",
    discord.AuditLogAction.sticker_delete: "anti_sticker_delete",
    discord.AuditLogAction.webhook_create: "anti_webhook_create",
    discord.AuditLogAction.webhook_update: "anti_webhook_update",
    discord.AuditLogAction.webhook_delete: "anti_webhook_delete",
}

_FAILED = object()  # sentinel distinguishing "the call failed" from a real None return


# ============================================================
# DATABASE
# ============================================================

def _db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database():
    with _db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS antinuke_guild_config (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0,
                log_channel_id INTEGER,
                default_punishment TEXT NOT NULL DEFAULT 'strip_and_timeout'
            );

            CREATE TABLE IF NOT EXISTS antinuke_modules (
                guild_id INTEGER NOT NULL,
                module TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 0,
                threshold_count INTEGER NOT NULL DEFAULT 1,
                threshold_seconds INTEGER NOT NULL DEFAULT 1,
                punishment TEXT,
                PRIMARY KEY (guild_id, module)
            );

            CREATE TABLE IF NOT EXISTS antinuke_whitelist (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                added_by INTEGER,
                added_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS antinuke_extra_owners (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                added_by INTEGER,
                added_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS antinuke_whitelist_roles (
                guild_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                added_by INTEGER,
                added_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, role_id)
            );

            CREATE TABLE IF NOT EXISTS antinuke_extra_owner_roles (
                guild_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                added_by INTEGER,
                added_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, role_id)
            );

            CREATE TABLE IF NOT EXISTS antinuke_incidents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                module TEXT NOT NULL,
                actor_id INTEGER,
                actor_name TEXT,
                target_id INTEGER,
                detail TEXT,
                punishment TEXT,
                punishment_result TEXT,
                recovery_result TEXT,
                removed_role_ids TEXT,
                restored INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS antinuke_migrations (
                name TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
        """)

        # One-time migration: force every already-saved module threshold to
        # 1 action / 1 second, matching the new MODULE_DEFS defaults above.
        # Guarded by antinuke_migrations so it only ever runs once per bot
        # database, even across restarts/redeploys — it will not re-stomp
        # thresholds a server owner deliberately widens afterward.
        already_applied = db.execute(
            "SELECT 1 FROM antinuke_migrations WHERE name = ?",
            ("instant_trigger_threshold_reset",),
        ).fetchone()
        if already_applied is None:
            db.execute(
                "UPDATE antinuke_modules SET threshold_count = 1, threshold_seconds = 1"
            )
            db.execute(
                "INSERT INTO antinuke_migrations (name, applied_at) VALUES (?, ?)",
                ("instant_trigger_threshold_reset", datetime.now(timezone.utc).isoformat()),
            )


def get_guild_config(guild_id):
    with _db() as db:
        row = db.execute(
            "SELECT * FROM antinuke_guild_config WHERE guild_id = ?", (guild_id,)
        ).fetchone()
        if row is None:
            db.execute(
                "INSERT INTO antinuke_guild_config (guild_id, enabled, default_punishment) "
                "VALUES (?, 0, 'strip_and_timeout')",
                (guild_id,),
            )
            row = db.execute(
                "SELECT * FROM antinuke_guild_config WHERE guild_id = ?", (guild_id,)
            ).fetchone()
        return dict(row)


def set_guild_enabled(guild_id, enabled):
    get_guild_config(guild_id)
    with _db() as db:
        db.execute(
            "UPDATE antinuke_guild_config SET enabled = ? WHERE guild_id = ?",
            (1 if enabled else 0, guild_id),
        )


def set_log_channel(guild_id, channel_id):
    get_guild_config(guild_id)
    with _db() as db:
        db.execute(
            "UPDATE antinuke_guild_config SET log_channel_id = ? WHERE guild_id = ?",
            (channel_id, guild_id),
        )


def set_default_punishment(guild_id, punishment):
    get_guild_config(guild_id)
    with _db() as db:
        db.execute(
            "UPDATE antinuke_guild_config SET default_punishment = ? WHERE guild_id = ?",
            (punishment, guild_id),
        )


def get_module_config(guild_id, module):
    defaults = MODULE_DEFS[module]
    with _db() as db:
        row = db.execute(
            "SELECT * FROM antinuke_modules WHERE guild_id = ? AND module = ?",
            (guild_id, module),
        ).fetchone()
        if row is None:
            db.execute(
                "INSERT INTO antinuke_modules (guild_id, module, enabled, threshold_count, threshold_seconds) "
                "VALUES (?, ?, 0, ?, ?)",
                (guild_id, module, defaults["count"], defaults["seconds"]),
            )
            row = db.execute(
                "SELECT * FROM antinuke_modules WHERE guild_id = ? AND module = ?",
                (guild_id, module),
            ).fetchone()
        return dict(row)


def get_all_module_rows(guild_id):
    return {module: get_module_config(guild_id, module) for module in MODULE_DEFS}


def set_module_enabled(guild_id, module, enabled):
    get_module_config(guild_id, module)
    with _db() as db:
        db.execute(
            "UPDATE antinuke_modules SET enabled = ? WHERE guild_id = ? AND module = ?",
            (1 if enabled else 0, guild_id, module),
        )


def set_all_modules_enabled(guild_id, enabled):
    for module in MODULE_DEFS:
        set_module_enabled(guild_id, module, enabled)


def set_module_threshold(guild_id, module, count, seconds):
    get_module_config(guild_id, module)
    with _db() as db:
        db.execute(
            "UPDATE antinuke_modules SET threshold_count = ?, threshold_seconds = ? "
            "WHERE guild_id = ? AND module = ?",
            (count, seconds, guild_id, module),
        )


def set_module_punishment(guild_id, module, punishment):
    get_module_config(guild_id, module)
    with _db() as db:
        db.execute(
            "UPDATE antinuke_modules SET punishment = ? WHERE guild_id = ? AND module = ?",
            (punishment, guild_id, module),
        )


# ---- per-user whitelist ----------------------------------------------------

def add_whitelist(guild_id, user_id, added_by):
    with _db() as db:
        db.execute(
            "INSERT OR REPLACE INTO antinuke_whitelist (guild_id, user_id, added_by, added_at) "
            "VALUES (?, ?, ?, ?)",
            (guild_id, user_id, added_by, datetime.now(timezone.utc).isoformat()),
        )


def remove_whitelist(guild_id, user_id):
    with _db() as db:
        db.execute(
            "DELETE FROM antinuke_whitelist WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )


def list_whitelist(guild_id):
    with _db() as db:
        return [row["user_id"] for row in db.execute(
            "SELECT user_id FROM antinuke_whitelist WHERE guild_id = ?", (guild_id,)
        ).fetchall()]


def is_whitelisted_user(guild_id, user_id):
    with _db() as db:
        return db.execute(
            "SELECT 1 FROM antinuke_whitelist WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone() is not None


# ---- per-role whitelist ------------------------------------------------

def add_whitelist_role(guild_id, role_id, added_by):
    with _db() as db:
        db.execute(
            "INSERT OR REPLACE INTO antinuke_whitelist_roles (guild_id, role_id, added_by, added_at) "
            "VALUES (?, ?, ?, ?)",
            (guild_id, role_id, added_by, datetime.now(timezone.utc).isoformat()),
        )


def remove_whitelist_role(guild_id, role_id):
    with _db() as db:
        db.execute(
            "DELETE FROM antinuke_whitelist_roles WHERE guild_id = ? AND role_id = ?",
            (guild_id, role_id),
        )


def list_whitelist_roles(guild_id):
    with _db() as db:
        return [row["role_id"] for row in db.execute(
            "SELECT role_id FROM antinuke_whitelist_roles WHERE guild_id = ?", (guild_id,)
        ).fetchall()]


def is_whitelisted_role(guild_id, role_id):
    with _db() as db:
        return db.execute(
            "SELECT 1 FROM antinuke_whitelist_roles WHERE guild_id = ? AND role_id = ?",
            (guild_id, role_id),
        ).fetchone() is not None


def is_whitelisted(guild, user_id):
    """True if the user is individually whitelisted, OR currently holds a
    role that has been whitelisted. Accepts a discord.Guild so member role
    ids can be checked live (no need to keep role membership in sync)."""
    if is_whitelisted_user(guild.id, user_id):
        return True
    role_ids = list_whitelist_roles(guild.id)
    if not role_ids:
        return False
    member = guild.get_member(user_id)
    if member is None:
        return False
    member_role_ids = {role.id for role in member.roles}
    return any(rid in member_role_ids for rid in role_ids)


# ---- per-user ExtraOwners ----------------------------------------------

def add_extra_owner(guild_id, user_id, added_by):
    with _db() as db:
        db.execute(
            "INSERT OR REPLACE INTO antinuke_extra_owners (guild_id, user_id, added_by, added_at) "
            "VALUES (?, ?, ?, ?)",
            (guild_id, user_id, added_by, datetime.now(timezone.utc).isoformat()),
        )


def remove_extra_owner(guild_id, user_id):
    with _db() as db:
        db.execute(
            "DELETE FROM antinuke_extra_owners WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )


def list_extra_owners(guild_id):
    with _db() as db:
        return [row["user_id"] for row in db.execute(
            "SELECT user_id FROM antinuke_extra_owners WHERE guild_id = ?", (guild_id,)
        ).fetchall()]


def is_extra_owner_user(guild_id, user_id):
    with _db() as db:
        return db.execute(
            "SELECT 1 FROM antinuke_extra_owners WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone() is not None


# ---- per-role ExtraOwners ------------------------------------------------

def add_extra_owner_role(guild_id, role_id, added_by):
    with _db() as db:
        db.execute(
            "INSERT OR REPLACE INTO antinuke_extra_owner_roles (guild_id, role_id, added_by, added_at) "
            "VALUES (?, ?, ?, ?)",
            (guild_id, role_id, added_by, datetime.now(timezone.utc).isoformat()),
        )


def remove_extra_owner_role(guild_id, role_id):
    with _db() as db:
        db.execute(
            "DELETE FROM antinuke_extra_owner_roles WHERE guild_id = ? AND role_id = ?",
            (guild_id, role_id),
        )


def list_extra_owner_roles(guild_id):
    with _db() as db:
        return [row["role_id"] for row in db.execute(
            "SELECT role_id FROM antinuke_extra_owner_roles WHERE guild_id = ?", (guild_id,)
        ).fetchall()]


def is_extra_owner_role(guild_id, role_id):
    with _db() as db:
        return db.execute(
            "SELECT 1 FROM antinuke_extra_owner_roles WHERE guild_id = ? AND role_id = ?",
            (guild_id, role_id),
        ).fetchone() is not None


def is_extra_owner(guild, user_id):
    """True if the user is individually an ExtraOwner, OR currently holds
    a role that has been granted ExtraOwner. A role ExtraOwner gets the
    exact same rights as a user ExtraOwner: full panel/config access plus
    punishment-exemption. Accepts a discord.Guild so role membership is
    always checked live against the member's current roles."""
    if is_extra_owner_user(guild.id, user_id):
        return True
    role_ids = list_extra_owner_roles(guild.id)
    if not role_ids:
        return False
    member = guild.get_member(user_id)
    if member is None:
        return False
    member_role_ids = {role.id for role in member.roles}
    return any(rid in member_role_ids for rid in role_ids)


def record_incident(guild_id, module, actor_id, actor_name, target_id, detail,
                     punishment, punishment_result, recovery_result, removed_role_ids):
    role_str = ",".join(str(r) for r in removed_role_ids) if removed_role_ids else None
    with _db() as db:
        db.execute(
            "INSERT INTO antinuke_incidents "
            "(guild_id, module, actor_id, actor_name, target_id, detail, punishment, "
            "punishment_result, recovery_result, removed_role_ids, restored, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (guild_id, module, actor_id, actor_name, target_id, detail, punishment,
             punishment_result, recovery_result, role_str, datetime.now(timezone.utc).isoformat()),
        )


def get_recent_incidents(guild_id, limit=10):
    with _db() as db:
        return db.execute(
            "SELECT * FROM antinuke_incidents WHERE guild_id = ? ORDER BY id DESC LIMIT ?",
            (guild_id, limit),
        ).fetchall()


def get_restorable_incident(guild_id, user_id):
    with _db() as db:
        return db.execute(
            "SELECT * FROM antinuke_incidents WHERE guild_id = ? AND actor_id = ? "
            "AND removed_role_ids IS NOT NULL AND restored = 0 ORDER BY id DESC LIMIT 1",
            (guild_id, user_id),
        ).fetchone()


def mark_incident_restored(incident_id):
    with _db() as db:
        db.execute("UPDATE antinuke_incidents SET restored = 1 WHERE id = ?", (incident_id,))


# ============================================================
# EMBED BUILDERS
# ============================================================

def _log_channel_display(cfg):
    return f"<#{cfg['log_channel_id']}>" if cfg["log_channel_id"] else "*Not set*"


def build_overview_embed(guild):
    cfg = get_guild_config(guild.id)
    modules = get_all_module_rows(guild.id)
    armed = sum(1 for m in modules.values() if m["enabled"])
    total = len(MODULE_DEFS)
    master_state = "🟢 Active" if cfg["enabled"] else "🔴 Inactive — turn on Master Protection below"

    description = (
        f"**Master Protection:** {master_state}\n"
        f"**Modules Armed:** {armed}/{total}\n"
        f"**Default Punishment:** {PUNISHMENT_LABELS.get(cfg['default_punishment'], cfg['default_punishment'])}\n"
        f"**Log Channel:** {_log_channel_display(cfg)}"
    )

    embed = discord.Embed(
        title="🟣 Veyro Security Control Center",
        description=description,
        color=VEYRO_PURPLE,
        timestamp=datetime.now(timezone.utc),
    )

    for cat in CATEGORIES.values():
        lines = []
        for module in cat["modules"]:
            state = "🟢" if modules[module]["enabled"] else "⚪"
            lines.append(f"{state} {MODULE_DEFS[module]['label']}")
        embed.add_field(name=cat["label"], value="\n".join(lines), inline=True)

    embed.set_footer(text=f"{BRAND_FOOTER} • Select a category below to configure it")
    return embed


def build_category_embed(guild, category_key, active_module=None):
    cat = CATEGORIES[category_key]
    embed = discord.Embed(
        title=f"🟣 {cat['label']}",
        color=VEYRO_PURPLE,
        timestamp=datetime.now(timezone.utc),
    )

    lines = []
    for module in cat["modules"]:
        row = get_module_config(guild.id, module)
        state = "🟢 On" if row["enabled"] else "⚪ Off"
        punishment = row["punishment"] or "server default"
        lines.append(
            f"**{MODULE_DEFS[module]['label']}** — {state}\n"
            f"　Trigger: {row['threshold_count']} in {row['threshold_seconds']}s • Punishment: {punishment}"
        )
    embed.description = "\n\n".join(lines)

    if active_module:
        row = get_module_config(guild.id, active_module)
        state = "🟢 Enabled" if row["enabled"] else "⚪ Disabled"
        embed.add_field(
            name=f"Selected: {MODULE_DEFS[active_module]['label']}",
            value=(
                f"Status: {state}\n"
                f"Threshold: **{row['threshold_count']}** action(s) per **{row['threshold_seconds']}s**\n"
                f"Punishment override: **{row['punishment'] or 'server default'}**\n\n"
                f"Use the buttons below to toggle, retune, or re-punish this module."
            ),
            inline=False,
        )

    embed.set_footer(text=BRAND_FOOTER)
    return embed


def build_incident_embed(guild, module_key, actor_display, detail, punishment_key, punishment_result, recovery_note):
    embed = discord.Embed(
        title=f"🟣 Veyro Anti-Nuke Triggered — {MODULE_DEFS[module_key]['label']}",
        color=VEYRO_PURPLE,
        timestamp=datetime.now(timezone.utc),
    )
    embed.add_field(name="Actor", value=str(actor_display), inline=False)
    embed.add_field(name="Detail", value=detail or "—", inline=False)
    embed.add_field(
        name="Punishment",
        value=f"{PUNISHMENT_LABELS.get(punishment_key, punishment_key)}\nResult: {punishment_result}",
        inline=True,
    )
    if recovery_note:
        embed.add_field(name="Recovery", value=recovery_note, inline=True)
    embed.set_footer(text=BRAND_FOOTER)
    return embed


# ============================================================
# COG
# ============================================================

class VeyroAntiNuke(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        self._FAILED = _FAILED
        # In-memory sliding-window burst counters: (guild_id, module, actor_id) -> deque[timestamps]
        self.action_log = defaultdict(deque)
        # Short-lived caches of the last known state of deleted channels/roles,
        # used to recreate them. (object, monotonic_timestamp)
        self.recent_deleted_channels = {}
        self.recent_deleted_roles = {}

        initialize_database()
        self.cleanup_task.start()

    def cog_unload(self):
        self.cleanup_task.cancel()

    # ------------------------------------------------------------
    # Periodic housekeeping so long uptimes don't leak memory.
    # ------------------------------------------------------------

    @tasks.loop(minutes=5)
    async def cleanup_task(self):
        now = time.monotonic()

        stale_keys = []
        for key, dq in self.action_log.items():
            while dq and now - dq[0] > 3600:
                dq.popleft()
            if not dq:
                stale_keys.append(key)
        for key in stale_keys:
            self.action_log.pop(key, None)

        for cache in (self.recent_deleted_channels, self.recent_deleted_roles):
            expired = [k for k, (_obj, ts) in cache.items() if now - ts > 300]
            for k in expired:
                cache.pop(k, None)

    @cleanup_task.before_loop
    async def before_cleanup(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------
    # PERMISSION HELPERS
    # ------------------------------------------------------------

    async def is_exempt(self, guild, user_id):
        """True if this id must never be punished by the anti-nuke system."""
        if self.bot.user and user_id == self.bot.user.id:
            return True
        if guild.owner_id and user_id == guild.owner_id:
            return True
        try:
            if await self.bot.is_owner(discord.Object(id=user_id)):
                return True
        except Exception:
            pass
        if is_extra_owner(guild, user_id):
            return True
        if is_whitelisted(guild, user_id):
            return True
        return False

    async def can_configure(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        user = interaction.user
        if guild is None:
            return False
        try:
            if await self.bot.is_owner(user):
                return True
        except Exception:
            pass
        if user.id == guild.owner_id:
            return True
        if is_extra_owner(guild, user.id):
            return True
        if is_whitelisted(guild, user.id):
            return True
        return False

    async def deny_message(self, interaction: discord.Interaction):
        text = "🟣 your not extraowner or whitelisted"
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    # ------------------------------------------------------------
    # NETWORK SAFETY WRAPPER (rate-limit aware)
    # ------------------------------------------------------------

    async def _safe(self, factory, *, label="", retries=1):
        attempt = 0
        while True:
            try:
                return await factory()
            except discord.HTTPException as error:
                status = getattr(error, "status", None)
                if status == 429 and attempt < retries:
                    retry_after = getattr(error, "retry_after", 1.5) or 1.5
                    logger.warning(
                        "Veyro Anti-Nuke rate limited during %s, retrying in %.1fs",
                        label, retry_after,
                    )
                    await asyncio.sleep(min(retry_after, 10))
                    attempt += 1
                    continue
                logger.warning("Veyro Anti-Nuke HTTP error during %s: %s", label, error)
                return self._FAILED
            except discord.Forbidden as error:
                logger.warning("Veyro Anti-Nuke missing permissions during %s: %s", label, error)
                return self._FAILED
            except Exception:
                logger.exception("Veyro Anti-Nuke unexpected error during %s", label)
                return self._FAILED

    # ------------------------------------------------------------
    # BURST-THRESHOLD COUNTER
    # ------------------------------------------------------------

    def bump_counter(self, guild_id, module_key, actor_id, window_seconds, count_needed):
        now = time.monotonic()
        key = (guild_id, module_key, actor_id)
        dq = self.action_log[key]
        dq.append(now)
        while dq and now - dq[0] > window_seconds:
            dq.popleft()
        if len(dq) >= count_needed:
            dq.clear()
            return True
        return False

    # ------------------------------------------------------------
    # PUNISHMENT EXECUTION
    # ------------------------------------------------------------

    async def _ban(self, guild, user_id, reason):
        result = await self._safe(
            lambda: guild.ban(discord.Object(id=user_id), reason=reason, delete_message_seconds=0),
            label="punish-ban",
        )
        return result is not self._FAILED

    async def apply_punishment(self, guild, actor_id, reason, punishment_key):
        result = {"punishment_result": "skipped", "removed_role_ids": None}

        if actor_id == guild.owner_id or (self.bot.user and actor_id == self.bot.user.id):
            result["punishment_result"] = "skipped (protected account)"
            return result

        member = guild.get_member(actor_id)
        if member is None:
            try:
                member = await guild.fetch_member(actor_id)
            except discord.HTTPException:
                member = None

        if member is None:
            if punishment_key == "ban":
                ok = await self._ban(guild, actor_id, reason)
                result["punishment_result"] = "banned" if ok else "failed (ban)"
            else:
                result["punishment_result"] = "skipped (actor is not currently a member)"
            return result

        if punishment_key == "ban":
            ok = await self._ban(guild, actor_id, reason)
            result["punishment_result"] = "banned" if ok else "failed (ban)"

        elif punishment_key == "kick":
            outcome = await self._safe(lambda: member.kick(reason=reason), label="punish-kick")
            ok = outcome is not self._FAILED
            result["punishment_result"] = "kicked" if ok else "failed (kick)"

        elif punishment_key == "timeout":
            outcome = await self._safe(
                lambda: member.timeout(TIMEOUT_DURATION, reason=reason), label="punish-timeout"
            )
            ok = outcome is not self._FAILED
            result["punishment_result"] = "timed out for 1h" if ok else "failed (timeout)"

        elif punishment_key in ("strip_and_timeout", "roles_only"):
            bot_top = guild.me.top_role if guild.me else None
            removable = [
                role for role in member.roles
                if bot_top and role != guild.default_role and not role.managed and role < bot_top
            ]
            removed_ids = [role.id for role in removable]

            if removable:
                outcome = await self._safe(
                    lambda: member.remove_roles(*removable, reason=reason), label="punish-strip-roles"
                )
                stripped_ok = outcome is not self._FAILED
            else:
                stripped_ok = True

            result["removed_role_ids"] = removed_ids if stripped_ok and removed_ids else None

            if punishment_key == "strip_and_timeout":
                outcome = await self._safe(
                    lambda: member.timeout(TIMEOUT_DURATION, reason=reason), label="punish-timeout"
                )
                timeout_ok = outcome is not self._FAILED
                if stripped_ok and timeout_ok:
                    result["punishment_result"] = f"stripped {len(removed_ids)} role(s) + timed out for 1h"
                else:
                    result["punishment_result"] = "partially failed (check my role position/permissions)"
            else:
                result["punishment_result"] = (
                    f"stripped {len(removed_ids)} role(s)" if stripped_ok else "failed (strip roles)"
                )

        else:
            result["punishment_result"] = f"unknown punishment '{punishment_key}'"

        return result

    async def finalize_incident(self, guild, module_key, actor_id, actor_display,
                                 target_id, detail, revert_note):
        cfg = get_guild_config(guild.id)
        mod_cfg = get_module_config(guild.id, module_key)
        punishment_key = mod_cfg["punishment"] or cfg["default_punishment"]
        reason = f"Veyro Anti-Nuke: {MODULE_DEFS[module_key]['label']}"

        result = await self.apply_punishment(guild, actor_id, reason, punishment_key)

        record_incident(
            guild.id, module_key, actor_id, str(actor_display), target_id, detail,
            punishment_key, result["punishment_result"], revert_note, result["removed_role_ids"],
        )

        await self.send_incident_log(
            guild, module_key, actor_display, detail, punishment_key,
            result["punishment_result"], revert_note,
        )

    async def send_incident_log(self, guild, module_key, actor_display, detail,
                                 punishment_key, punishment_result, revert_note):
        cfg = get_guild_config(guild.id)
        channel = guild.get_channel(cfg["log_channel_id"]) if cfg["log_channel_id"] else None
        if channel is None:
            return
        embed = build_incident_embed(
            guild, module_key, actor_display, detail, punishment_key, punishment_result, revert_note
        )
        await self._safe(
            lambda: channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none()),
            label="send-incident-log",
        )

    # ------------------------------------------------------------
    # RECOVERY HELPERS
    # ------------------------------------------------------------

    async def recreate_channel(self, guild, old_channel):
        reason = "Veyro Anti-Nuke: restoring deleted channel"
        try:
            overwrites = old_channel.overwrites
        except Exception:
            overwrites = {}
        category = getattr(old_channel, "category", None)
        ctype = getattr(old_channel, "type", discord.ChannelType.text)

        try:
            if ctype == discord.ChannelType.category:
                new_channel = await guild.create_category(
                    name=old_channel.name, overwrites=overwrites, reason=reason
                )
            elif ctype == discord.ChannelType.voice:
                new_channel = await guild.create_voice_channel(
                    name=old_channel.name, category=category, overwrites=overwrites,
                    bitrate=getattr(old_channel, "bitrate", None) or 64000,
                    user_limit=getattr(old_channel, "user_limit", 0) or 0,
                    reason=reason,
                )
            elif ctype == discord.ChannelType.stage_voice:
                new_channel = await guild.create_stage_channel(
                    name=old_channel.name, category=category, overwrites=overwrites, reason=reason
                )
            elif ctype == discord.ChannelType.forum:
                new_channel = await guild.create_forum(
                    name=old_channel.name, category=category, overwrites=overwrites, reason=reason
                )
            else:
                new_channel = await guild.create_text_channel(
                    name=old_channel.name, category=category, overwrites=overwrites,
                    topic=getattr(old_channel, "topic", None),
                    nsfw=getattr(old_channel, "nsfw", False),
                    slowmode_delay=getattr(old_channel, "slowmode_delay", 0) or 0,
                    reason=reason,
                )
        except (discord.Forbidden, discord.HTTPException):
            return None
        except Exception:
            logger.exception("Veyro Anti-Nuke: unexpected error recreating channel")
            return None

        try:
            await new_channel.edit(position=old_channel.position)
        except Exception:
            pass

        return new_channel

    async def recreate_role(self, guild, old_role):
        reason = "Veyro Anti-Nuke: restoring deleted role"
        try:
            new_role = await guild.create_role(
                name=old_role.name,
                permissions=old_role.permissions,
                colour=old_role.colour,
                hoist=old_role.hoist,
                mentionable=old_role.mentionable,
                reason=reason,
            )
        except (discord.Forbidden, discord.HTTPException):
            return None
        except Exception:
            logger.exception("Veyro Anti-Nuke: unexpected error recreating role")
            return None

        try:
            await new_role.edit(position=old_role.position)
        except Exception:
            pass

        return new_role

    async def _wait_for_cache(self, cache, key, attempts=6, delay=0.3):
        entry = cache.pop(key, None)
        if entry is not None:
            return entry[0]
        for _ in range(attempts):
            await asyncio.sleep(delay)
            entry = cache.pop(key, None)
            if entry is not None:
                return entry[0]
        return None

    # ------------------------------------------------------------
    # SNAPSHOT LISTENERS (feed the recovery caches above)
    # ------------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        self.recent_deleted_channels[channel.id] = (channel, time.monotonic())

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role):
        self.recent_deleted_roles[role.id] = (role, time.monotonic())

    # ------------------------------------------------------------
    # MAIN DETECTION: audit-log driven modules
    # ------------------------------------------------------------

    def has_dangerous_perms(self, role_or_perms):
        perms = getattr(role_or_perms, "permissions", role_or_perms)
        return any(getattr(perms, name, False) for name in DANGEROUS_PERM_NAMES)

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        guild = entry.guild
        if guild is None:
            return

        module_key = ACTION_TO_MODULE.get(entry.action)
        if module_key is None:
            return

        cfg = get_guild_config(guild.id)
        if not cfg["enabled"]:
            return

        mod_cfg = get_module_config(guild.id, module_key)
        if not mod_cfg["enabled"]:
            return

        actor_id = entry.user_id
        if actor_id is None:
            return

        if await self.is_exempt(guild, actor_id):
            return

        try:
            await self._dispatch(entry, guild, module_key, mod_cfg, actor_id)
        except Exception:
            logger.exception(
                "Veyro Anti-Nuke: unhandled error processing %s in guild %s",
                module_key, guild.id,
            )

    async def _dispatch(self, entry, guild, module_key, mod_cfg, actor_id):
        actor_display = entry.user if entry.user else f"User `{actor_id}`"
        target_id = getattr(entry.target, "id", None)

        handler = getattr(self, f"_handle_{module_key}", None)
        if handler is not None:
            await handler(entry, guild, mod_cfg, actor_id, actor_display, target_id)
            return

        # Generic fallback: plain burst counter, log only, no revert.
        triggered = self.bump_counter(
            guild.id, module_key, actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]
        )
        if triggered:
            await self.finalize_incident(
                guild, module_key, actor_id, actor_display, target_id,
                f"{MODULE_DEFS[module_key]['label']} burst detected.", None,
            )

    # ---- member protection -------------------------------------------------

    async def _handle_anti_ban(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_ban", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        revert_note = "Could not unban target (check my Ban Members permission)."
        if target_id is not None:
            result = await self._safe(
                lambda: guild.unban(discord.Object(id=target_id), reason="Veyro Anti-Nuke: reverting unauthorized ban"),
                label="revert-ban",
            )
            if result is not self._FAILED:
                revert_note = "Target has been unbanned."
        await self.finalize_incident(
            guild, "anti_ban", actor_id, actor_display, target_id,
            f"Banned target `{target_id}` (burst detected).", revert_note,
        )

    async def _handle_anti_unban(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_unban", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        await self.finalize_incident(
            guild, "anti_unban", actor_id, actor_display, target_id,
            f"Unbanned target `{target_id}` (burst detected).",
            "No automatic revert — re-banning without the original context would itself be risky.",
        )

    async def _handle_anti_kick(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_kick", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        await self.finalize_incident(
            guild, "anti_kick", actor_id, actor_display, target_id,
            f"Kicked target `{target_id}` (burst detected).",
            "Discord does not allow a kicked member to be rejoined automatically.",
        )

    async def _handle_anti_bot(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_bot", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        revert_note = "Could not remove the bot (check my Kick Members permission)."
        if target_id is not None:
            bot_member = guild.get_member(target_id)
            if bot_member is not None:
                outcome = await self._safe(
                    lambda: bot_member.kick(reason="Veyro Anti-Nuke: unauthorized bot addition"),
                    label="revert-bot-add",
                )
                if outcome is not self._FAILED:
                    revert_note = "The unauthorized bot was removed."
        await self.finalize_incident(
            guild, "anti_bot", actor_id, actor_display, target_id,
            f"Added bot `{target_id}` to the server without authorization.", revert_note,
        )

    async def _handle_anti_prune(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        try:
            members_removed = int(getattr(entry.extra, "members_removed", 0) or 0)
        except (TypeError, ValueError):
            members_removed = 0
        if members_removed < mod_cfg["threshold_count"]:
            return
        await self.finalize_incident(
            guild, "anti_prune", actor_id, actor_display, None,
            f"Pruned {members_removed} inactive member(s) in one action.",
            "Pruned members cannot be automatically re-invited.",
        )

    async def _handle_anti_member_role_update(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        roles_added = list(getattr(entry.after, "roles", None) or [])
        dangerous = [role for role in roles_added if self.has_dangerous_perms(role)]

        if dangerous:
            member = guild.get_member(target_id) if target_id else None
            revert_note = "Could not remove the granted role(s) — check my Manage Roles permission/position."
            if member is not None:
                bot_top = guild.me.top_role if guild.me else None
                removable = [r for r in dangerous if bot_top and r < bot_top]
                if removable:
                    outcome = await self._safe(
                        lambda: member.remove_roles(*removable, reason="Veyro Anti-Nuke: reverting dangerous role grant"),
                        label="revert-dangerous-role-grant",
                    )
                    if outcome is not self._FAILED:
                        revert_note = f"Removed {len(removable)} dangerous role(s) from the target."
            names = ", ".join(r.name for r in dangerous)
            await self.finalize_incident(
                guild, "anti_member_role_update", actor_id, actor_display, target_id,
                f"Granted a high-permission role to `{target_id}`: {names}", revert_note,
            )
            return

        if self.bump_counter(guild.id, "anti_member_role_update", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            await self.finalize_incident(
                guild, "anti_member_role_update", actor_id, actor_display, target_id,
                "Repeated role grants/removals on members (burst detected).", None,
            )

    # ---- server structure ---------------------------------------------------

    async def _handle_anti_channel_create(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_channel_create", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        channel = guild.get_channel(target_id) if target_id else None
        revert_note = "Could not locate the created channel to remove it."
        if channel is not None:
            outcome = await self._safe(
                lambda: channel.delete(reason="Veyro Anti-Nuke: removing unauthorized channel"),
                label="revert-channel-create",
            )
            revert_note = "The unauthorized channel was removed." if outcome is not self._FAILED else "Failed to remove the channel (check my permissions)."
        name = channel.name if channel else target_id
        await self.finalize_incident(
            guild, "anti_channel_create", actor_id, actor_display, target_id,
            f"Created channel `{name}` (burst detected).", revert_note,
        )

    async def _handle_anti_channel_update(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_channel_update", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        await self.finalize_incident(
            guild, "anti_channel_update", actor_id, actor_display, target_id,
            f"Repeated edits to channel `{target_id}` (burst detected).",
            "Arbitrary channel edits are not automatically reverted.",
        )

    async def _handle_anti_channel_delete(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_channel_delete", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        cached = await self._wait_for_cache(self.recent_deleted_channels, target_id) if target_id else None
        if cached is not None:
            new_channel = await self.recreate_channel(guild, cached)
            revert_note = f"Recreated as {new_channel.mention}." if new_channel else "Recreation failed — check my Manage Channels permission."
            name = cached.name
        else:
            revert_note = "The deleted channel's data was unavailable; it could not be recreated."
            name = target_id
        await self.finalize_incident(
            guild, "anti_channel_delete", actor_id, actor_display, target_id,
            f"Deleted channel `{name}` (burst detected).", revert_note,
        )

    async def _handle_anti_server_update(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        changed = []
        for attr in SENSITIVE_GUILD_ATTRS:
            before_val = getattr(entry.before, attr, None)
            after_val = getattr(entry.after, attr, None)
            if before_val != after_val and (before_val is not None or after_val is not None):
                changed.append(attr)

        if not changed:
            return  # informational-only change; nothing sensitive, skip to avoid false positives

        if not self.bump_counter(guild.id, "anti_server_update", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return

        await self.finalize_incident(
            guild, "anti_server_update", actor_id, actor_display, None,
            f"Changed sensitive server setting(s): {', '.join(changed)}",
            "Server-wide settings are not automatically reverted — review and restore manually if needed.",
        )

    # ---- roles & permissions -------------------------------------------------

    async def _handle_anti_role_create(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_role_create", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        role = guild.get_role(target_id) if target_id else None
        revert_note = "Could not locate the created role to remove it."
        if role is not None:
            outcome = await self._safe(
                lambda: role.delete(reason="Veyro Anti-Nuke: removing unauthorized role"),
                label="revert-role-create",
            )
            revert_note = "The unauthorized role was removed." if outcome is not self._FAILED else "Failed to remove the role (check my Manage Roles permission/position)."
        name = role.name if role else target_id
        await self.finalize_incident(
            guild, "anti_role_create", actor_id, actor_display, target_id,
            f"Created role `{name}` (burst detected).", revert_note,
        )

    async def _handle_anti_role_update(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        before_perms = getattr(entry.before, "permissions", None)
        after_perms = getattr(entry.after, "permissions", None)

        if after_perms is not None and self.has_dangerous_perms(after_perms) and not (
            before_perms is not None and self.has_dangerous_perms(before_perms)
        ):
            role = guild.get_role(target_id) if target_id else None
            revert_note = "Could not revert the role's permissions — check my Manage Roles permission/position."
            if role is not None:
                safe_perms = before_perms if before_perms is not None else discord.Permissions.none()
                outcome = await self._safe(
                    lambda: role.edit(permissions=safe_perms, reason="Veyro Anti-Nuke: reverting dangerous permission grant"),
                    label="revert-role-permissions",
                )
                if outcome is not self._FAILED:
                    revert_note = "The role's dangerous permissions were reverted."
            await self.finalize_incident(
                guild, "anti_role_update", actor_id, actor_display, target_id,
                f"Granted dangerous permissions to role `{target_id}`.", revert_note,
            )
            return

        if self.bump_counter(guild.id, "anti_role_update", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            await self.finalize_incident(
                guild, "anti_role_update", actor_id, actor_display, target_id,
                f"Repeated edits to role `{target_id}` (burst detected).",
                "Non-permission role edits are not automatically reverted.",
            )

    async def _handle_anti_role_delete(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_role_delete", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        cached = await self._wait_for_cache(self.recent_deleted_roles, target_id) if target_id else None
        if cached is not None:
            new_role = await self.recreate_role(guild, cached)
            revert_note = f"Recreated as {new_role.mention}." if new_role else "Recreation failed — check my Manage Roles permission/position."
            name = cached.name
        else:
            revert_note = "The deleted role's data was unavailable; it could not be recreated."
            name = target_id
        await self.finalize_incident(
            guild, "anti_role_delete", actor_id, actor_display, target_id,
            f"Deleted role `{name}` (burst detected).", revert_note,
        )

    # ---- assets & branding -----------------------------------------------------

    async def _asset_create_handler(self, module_key, fetch_target, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, module_key, actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        obj = fetch_target(guild, target_id) if target_id else None
        revert_note = "Could not locate the created asset to remove it."
        if obj is not None:
            outcome = await self._safe(
                lambda: obj.delete(reason=f"Veyro Anti-Nuke: removing unauthorized {module_key}"),
                label=f"revert-{module_key}",
            )
            revert_note = "The unauthorized asset was removed." if outcome is not self._FAILED else "Failed to remove the asset (check my permissions)."
        await self.finalize_incident(
            guild, module_key, actor_id, actor_display, target_id,
            f"Created a new asset (burst detected).", revert_note,
        )

    async def _asset_update_handler(self, module_key, fetch_target, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        before_name = getattr(entry.before, "name", None)
        after_name = getattr(entry.after, "name", None)
        renamed_back = False

        if before_name and after_name and before_name != after_name:
            obj = fetch_target(guild, target_id) if target_id else None
            if obj is not None:
                outcome = await self._safe(
                    lambda: obj.edit(name=before_name, reason="Veyro Anti-Nuke: reverting unauthorized rename"),
                    label=f"revert-{module_key}-rename",
                )
                renamed_back = outcome is not self._FAILED

        if not self.bump_counter(guild.id, module_key, actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return

        revert_note = "Name reverted to its original value." if renamed_back else "No automatic revert available beyond the name."
        await self.finalize_incident(
            guild, module_key, actor_id, actor_display, target_id,
            "Repeated asset edits (burst detected).", revert_note,
        )

    async def _asset_delete_handler(self, module_key, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, module_key, actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        await self.finalize_incident(
            guild, module_key, actor_id, actor_display, target_id,
            "Repeated asset deletions (burst detected).",
            "Image data for deleted emoji/stickers is not retained by Discord once removed, so the "
            "original asset cannot be automatically restored.",
        )

    async def _handle_anti_emoji_create(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        await self._asset_create_handler(
            "anti_emoji_create", lambda g, i: g.get_emoji(i), entry, guild, mod_cfg, actor_id, actor_display, target_id
        )

    async def _handle_anti_emoji_update(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        await self._asset_update_handler(
            "anti_emoji_update", lambda g, i: g.get_emoji(i), entry, guild, mod_cfg, actor_id, actor_display, target_id
        )

    async def _handle_anti_emoji_delete(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        await self._asset_delete_handler("anti_emoji_delete", entry, guild, mod_cfg, actor_id, actor_display, target_id)

    async def _handle_anti_sticker_create(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        await self._asset_create_handler(
            "anti_sticker_create", lambda g, i: discord.utils.get(g.stickers, id=i),
            entry, guild, mod_cfg, actor_id, actor_display, target_id,
        )

    async def _handle_anti_sticker_update(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        await self._asset_update_handler(
            "anti_sticker_update", lambda g, i: discord.utils.get(g.stickers, id=i),
            entry, guild, mod_cfg, actor_id, actor_display, target_id,
        )

    async def _handle_anti_sticker_delete(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        await self._asset_delete_handler("anti_sticker_delete", entry, guild, mod_cfg, actor_id, actor_display, target_id)

    # ---- communications & integrations -----------------------------------------

    async def _find_webhook(self, guild, entry, target_id):
        # The channel a webhook belongs to isn't on entry.extra for webhook
        # actions - it shows up as a before/after diff attribute instead.
        # Check all three spots defensively since exact audit log payload
        # shape can vary.
        channel_obj = (
            getattr(entry.extra, "channel", None)
            or getattr(entry.after, "channel", None)
            or getattr(entry.before, "channel", None)
        )
        channel = guild.get_channel(getattr(channel_obj, "id", None)) if channel_obj else None
        if channel is None:
            return None
        hooks = await self._safe(lambda: channel.webhooks(), label="fetch-webhooks")
        if hooks is self._FAILED:
            return None
        for hook in hooks:
            if hook.id == target_id:
                return hook
        return None

    async def _handle_anti_webhook_create(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_webhook_create", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        revert_note = "Could not locate the created webhook to remove it."
        webhook = await self._find_webhook(guild, entry, target_id) if target_id else None
        if webhook is not None:
            outcome = await self._safe(
                lambda: webhook.delete(reason="Veyro Anti-Nuke: removing unauthorized webhook"),
                label="revert-webhook-create",
            )
            revert_note = "The unauthorized webhook was removed." if outcome is not self._FAILED else "Failed to remove the webhook (check my Manage Webhooks permission)."
        await self.finalize_incident(
            guild, "anti_webhook_create", actor_id, actor_display, target_id,
            "Created a new webhook (burst detected).", revert_note,
        )

    async def _handle_anti_webhook_update(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_webhook_update", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        await self.finalize_incident(
            guild, "anti_webhook_update", actor_id, actor_display, target_id,
            "Repeated webhook edits (burst detected) — a redirected webhook can leak messages to another server.",
            "Webhook tokens cannot be restored automatically; consider deleting and recreating it.",
        )

    async def _handle_anti_webhook_delete(self, entry, guild, mod_cfg, actor_id, actor_display, target_id):
        if not self.bump_counter(guild.id, "anti_webhook_delete", actor_id, mod_cfg["threshold_seconds"], mod_cfg["threshold_count"]):
            return
        await self.finalize_incident(
            guild, "anti_webhook_delete", actor_id, actor_display, target_id,
            "Repeated webhook deletions (burst detected).",
            "A deleted webhook's token is gone permanently; a new one must be created manually.",
        )

    # ------------------------------------------------------------
    # ANTI-EVERYONE/HERE PING (message-based, not an audit log action)
    # ------------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.guild is None or message.author.bot:
            return
        if not message.mention_everyone:
            return

        guild = message.guild
        cfg = get_guild_config(guild.id)
        if not cfg["enabled"]:
            return

        mod_cfg = get_module_config(guild.id, "anti_everyone_ping")
        if not mod_cfg["enabled"]:
            return

        if await self.is_exempt(guild, message.author.id):
            return

        if not self.bump_counter(
            guild.id, "anti_everyone_ping", message.author.id,
            mod_cfg["threshold_seconds"], mod_cfg["threshold_count"],
        ):
            return

        revert_note = "Could not delete the message (check my Manage Messages permission)."
        outcome = await self._safe(lambda: message.delete(), label="delete-everyone-ping")
        if outcome is not self._FAILED:
            revert_note = "The message was deleted."

        await self.finalize_incident(
            guild, "anti_everyone_ping", message.author.id, message.author, message.channel.id,
            f"Pinged @everyone/@here in {message.channel.mention} (burst detected).", revert_note,
        )

    # ------------------------------------------------------------
    # SLASH COMMANDS
    # ------------------------------------------------------------

    # These are plain cog methods (not app_commands.command-decorated): the
    # slash commands themselves are module-level functions registered onto
    # antinuke_group below, matching the pattern commands/data_centre.py
    # already uses for grouped slash commands in this codebase. Each wrapper
    # looks this cog up via get_cog() and calls straight into these.

    async def do_panel(self, interaction: discord.Interaction):
        if not await self.can_configure(interaction):
            await self.deny_message(interaction)
            return
        view = MainPanelView(self, interaction.guild.id)
        await interaction.response.send_message(
            embed=build_overview_embed(interaction.guild), view=view
        )

    async def do_status(self, interaction: discord.Interaction):
        if not await self.can_configure(interaction):
            await self.deny_message(interaction)
            return
        await interaction.response.send_message(embed=build_overview_embed(interaction.guild), ephemeral=True)

    async def do_logs(self, interaction: discord.Interaction, amount: int):
        if not await self.can_configure(interaction):
            await self.deny_message(interaction)
            return

        rows = get_recent_incidents(interaction.guild.id, amount)
        embed = discord.Embed(
            title="🟣 Veyro Anti-Nuke — Recent Incidents",
            color=VEYRO_PURPLE,
            timestamp=datetime.now(timezone.utc),
        )
        if not rows:
            embed.description = "No incidents recorded yet."
        else:
            for row in rows:
                created = row["created_at"][:19].replace("T", " ")
                embed.add_field(
                    name=f"#{row['id']} • {MODULE_DEFS.get(row['module'], {}).get('label', row['module'])} • {created} UTC",
                    value=(
                        f"Actor: {row['actor_name']}\n"
                        f"{row['detail'] or '—'}\n"
                        f"Punishment: {row['punishment_result']}"
                        + (f"\nRecovery: {row['recovery_result']}" if row["recovery_result"] else "")
                    ),
                    inline=False,
                )
        embed.set_footer(text=BRAND_FOOTER)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def do_restore(self, interaction: discord.Interaction, user: discord.Member):
        if not await self.can_configure(interaction):
            await self.deny_message(interaction)
            return

        guild = interaction.guild
        incident = get_restorable_incident(guild.id, user.id)
        if incident is None:
            await interaction.response.send_message(
                "No recent role-strip incident was found for that member.", ephemeral=True
            )
            return

        role_ids = [int(r) for r in incident["removed_role_ids"].split(",") if r]
        bot_top = guild.me.top_role if guild.me else None
        roles = [
            role for rid in role_ids
            if (role := guild.get_role(rid)) is not None
            and not role.managed and bot_top and role < bot_top
        ]

        if not roles:
            await interaction.response.send_message(
                "None of the previously removed roles still exist or are assignable by me.", ephemeral=True
            )
            return

        outcome = await self._safe(
            lambda: user.add_roles(*roles, reason="Veyro Anti-Nuke: manual restore (false positive)"),
            label="restore-roles",
        )
        if outcome is self._FAILED:
            await interaction.response.send_message(
                "Discord rejected the role restoration — check my role position and permissions.", ephemeral=True
            )
            return

        mark_incident_restored(incident["id"])
        await interaction.response.send_message(
            f"✅ Restored {len(roles)} role(s) to {user.mention}.", ephemeral=True
        )


# ============================================================
# INTERACTIVE PANEL (buttons + dropdowns)
# ============================================================

class BasePanelView(discord.ui.View):
    def __init__(self, cog: VeyroAntiNuke, guild_id: int, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.cog = cog
        self.guild_id = guild_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await self.cog.can_configure(interaction):
            await self.cog.deny_message(interaction)
            return False
        return True


class CategorySelect(discord.ui.Select):
    def __init__(self, parent: "MainPanelView"):
        self.parent_view = parent
        options = [
            discord.SelectOption(label=cat["label"], value=key, description=f"{len(cat['modules'])} module(s)")
            for key, cat in CATEGORIES.items()
        ]
        super().__init__(placeholder="🧭 Choose a protection category to configure…", options=options, min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction):
        category_key = self.values[0]
        guild = interaction.guild
        view = CategoryView(self.parent_view.cog, guild.id, category_key)
        await interaction.response.edit_message(
            embed=build_category_embed(guild, category_key), view=view
        )


class PunishmentSelect(discord.ui.Select):
    def __init__(self, parent: "MainPanelView"):
        self.parent_view = parent
        options = [
            discord.SelectOption(label=PUNISHMENT_LABELS[key], value=key)
            for key in PUNISHMENT_ORDER
        ]
        super().__init__(placeholder="🎯 Set the server's default punishment…", options=options, min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction):
        set_default_punishment(self.parent_view.guild_id, self.values[0])
        await interaction.response.edit_message(
            embed=build_overview_embed(interaction.guild), view=self.parent_view
        )


class LogChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, parent: "MainPanelView"):
        self.parent_view = parent
        super().__init__(
            placeholder="📜 Choose a log channel for incident reports…",
            channel_types=[discord.ChannelType.text],
            min_values=1, max_values=1,
        )

    async def callback(self, interaction: discord.Interaction):
        selected = self.values[0]
        set_log_channel(self.parent_view.guild_id, selected.id)

        # discord.ui.ChannelSelect returns a lightweight
        # discord.app_commands.AppCommandChannel in self.values, which has
        # no .send() method. Resolve it to a real messageable channel first
        # — via its own .resolve() against the interaction's cache, falling
        # back to the guild's channel cache, then an API fetch — before
        # trying to send the confirmation embed into it.
        real_channel = selected.resolve() if hasattr(selected, "resolve") else selected
        if real_channel is None:
            real_channel = interaction.guild.get_channel(selected.id)
        if real_channel is None:
            real_channel = await self.parent_view.cog._safe(
                lambda: interaction.guild.fetch_channel(selected.id),
                label="resolve-log-channel",
            )
            if real_channel is self.parent_view.cog._FAILED:
                real_channel = None

        if real_channel is not None:
            confirm_embed = discord.Embed(
                description="🟣 This channel has been set as the **Veyro Anti-Nuke** incident log channel.",
                color=VEYRO_PURPLE,
                timestamp=datetime.now(timezone.utc),
            )
            confirm_embed.set_footer(text=BRAND_FOOTER)
            await self.parent_view.cog._safe(
                lambda: real_channel.send(embed=confirm_embed, allowed_mentions=discord.AllowedMentions.none()),
                label="confirm-log-channel-set",
            )

        await interaction.response.edit_message(
            embed=build_overview_embed(interaction.guild), view=self.parent_view
        )


class MainPanelView(BasePanelView):
    def __init__(self, cog, guild_id):
        super().__init__(cog, guild_id)
        self.add_item(CategorySelect(self))

        toggle_master = discord.ui.Button(label="Toggle Master Protection", emoji="🔌", style=discord.ButtonStyle.primary, row=1)
        toggle_master.callback = self.on_toggle_master
        self.add_item(toggle_master)

        enable_all = discord.ui.Button(label="Enable All", emoji="✅", style=discord.ButtonStyle.success, row=1)
        enable_all.callback = self.on_enable_all
        self.add_item(enable_all)

        disable_all = discord.ui.Button(label="Disable All", emoji="🚫", style=discord.ButtonStyle.danger, row=1)
        disable_all.callback = self.on_disable_all
        self.add_item(disable_all)

        whitelist_btn = discord.ui.Button(label="Manage Whitelist", emoji="🧑‍🤝‍🧑", style=discord.ButtonStyle.secondary, row=1)
        whitelist_btn.callback = self.on_manage_whitelist
        self.add_item(whitelist_btn)

        extra_owner_btn = discord.ui.Button(label="Manage ExtraOwners", emoji="👑", style=discord.ButtonStyle.secondary, row=1)
        extra_owner_btn.callback = self.on_manage_extra_owners
        self.add_item(extra_owner_btn)

        self.add_item(LogChannelSelect(self))
        self.add_item(PunishmentSelect(self))

        view_logs = discord.ui.Button(label="View Logs", emoji="📜", style=discord.ButtonStyle.secondary, row=4)
        view_logs.callback = self.on_view_logs
        self.add_item(view_logs)

        refresh = discord.ui.Button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary, row=4)
        refresh.callback = self.on_refresh
        self.add_item(refresh)

    async def on_toggle_master(self, interaction: discord.Interaction):
        cfg = get_guild_config(self.guild_id)
        set_guild_enabled(self.guild_id, not cfg["enabled"])
        await interaction.response.edit_message(embed=build_overview_embed(interaction.guild), view=self)

    async def on_enable_all(self, interaction: discord.Interaction):
        set_all_modules_enabled(self.guild_id, True)
        await interaction.response.edit_message(embed=build_overview_embed(interaction.guild), view=self)

    async def on_disable_all(self, interaction: discord.Interaction):
        set_all_modules_enabled(self.guild_id, False)
        await interaction.response.edit_message(embed=build_overview_embed(interaction.guild), view=self)

    async def on_refresh(self, interaction: discord.Interaction):
        await interaction.response.edit_message(embed=build_overview_embed(interaction.guild), view=self)

    async def on_manage_whitelist(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            "🧑‍🤝‍🧑 **Trusted Whitelist** — pick members or roles to add or remove. "
            "Whitelisted members (or anyone currently holding a whitelisted role) can never be "
            "punished by Veyro's anti-nuke system.",
            view=WhitelistManageView(self.cog, self.guild_id),
            ephemeral=True,
        )

    async def on_manage_extra_owners(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            "👑 **ExtraOwners** — pick members or roles to grant or revoke full Security Control Center "
            "access (equal to the server owner, for Veyro's anti-nuke system only). Anyone currently "
            "holding an ExtraOwner role gets the same access as an individually-added ExtraOwner.",
            view=ExtraOwnerManageView(self.cog, self.guild_id),
            ephemeral=True,
        )

    async def on_view_logs(self, interaction: discord.Interaction):
        rows = get_recent_incidents(self.guild_id, 10)
        embed = discord.Embed(title="🟣 Veyro Anti-Nuke — Recent Incidents", color=VEYRO_PURPLE,
                               timestamp=datetime.now(timezone.utc))
        if not rows:
            embed.description = "No incidents recorded yet."
        else:
            for row in rows:
                created = row["created_at"][:19].replace("T", " ")
                embed.add_field(
                    name=f"#{row['id']} • {MODULE_DEFS.get(row['module'], {}).get('label', row['module'])} • {created} UTC",
                    value=f"Actor: {row['actor_name']}\nPunishment: {row['punishment_result']}",
                    inline=False,
                )
        embed.set_footer(text=BRAND_FOOTER)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class ModuleSelect(discord.ui.Select):
    def __init__(self, parent: "CategoryView"):
        self.parent_view = parent
        options = []
        for module in CATEGORIES[parent.category_key]["modules"]:
            row = get_module_config(parent.guild_id, module)
            state = "🟢" if row["enabled"] else "⚪"
            options.append(discord.SelectOption(
                label=f"{state} {MODULE_DEFS[module]['label']}", value=module,
                default=(module == parent.active_module),
            ))
        super().__init__(placeholder="⚙️ Select a module to configure…", options=options, min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction):
        self.parent_view.active_module = self.values[0]
        await interaction.response.edit_message(
            embed=build_category_embed(interaction.guild, self.parent_view.category_key, self.parent_view.active_module),
            view=self.parent_view.rebuild(),
        )


class CategoryView(BasePanelView):
    def __init__(self, cog, guild_id, category_key, active_module=None):
        super().__init__(cog, guild_id)
        self.category_key = category_key
        self.active_module = active_module
        self._build()

    def rebuild(self):
        self.clear_items()
        self._build()
        return self

    def _build(self):
        self.add_item(ModuleSelect(self))

        toggle_btn = discord.ui.Button(label="Toggle Enable/Disable", emoji="🔁", style=discord.ButtonStyle.primary,
                                        row=1, disabled=self.active_module is None)
        toggle_btn.callback = self.on_toggle_module
        self.add_item(toggle_btn)

        threshold_btn = discord.ui.Button(label="Set Threshold", emoji="📈", style=discord.ButtonStyle.secondary,
                                           row=1, disabled=self.active_module is None)
        threshold_btn.callback = self.on_set_threshold
        self.add_item(threshold_btn)

        punishment_btn = discord.ui.Button(label="Set Punishment", emoji="🎯", style=discord.ButtonStyle.secondary,
                                            row=1, disabled=self.active_module is None)
        punishment_btn.callback = self.on_set_punishment
        self.add_item(punishment_btn)

        back_btn = discord.ui.Button(label="Back to Overview", emoji="🔙", style=discord.ButtonStyle.secondary, row=1)
        back_btn.callback = self.on_back
        self.add_item(back_btn)

    async def on_toggle_module(self, interaction: discord.Interaction):
        row = get_module_config(self.guild_id, self.active_module)
        set_module_enabled(self.guild_id, self.active_module, not row["enabled"])
        await interaction.response.edit_message(
            embed=build_category_embed(interaction.guild, self.category_key, self.active_module),
            view=self.rebuild(),
        )

    async def on_set_threshold(self, interaction: discord.Interaction):
        row = get_module_config(self.guild_id, self.active_module)
        await interaction.response.send_modal(
            ThresholdModal(self.guild_id, self.active_module, row["threshold_count"], row["threshold_seconds"])
        )

    async def on_set_punishment(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            f"🎯 Choose a punishment override for **{MODULE_DEFS[self.active_module]['label']}** "
            f"(or clear it to use the server default):",
            view=ModulePunishmentView(self.cog, self.guild_id, self.active_module),
            ephemeral=True,
        )

    async def on_back(self, interaction: discord.Interaction):
        view = MainPanelView(self.cog, self.guild_id)
        await interaction.response.edit_message(embed=build_overview_embed(interaction.guild), view=view)


class ModulePunishmentSelect(discord.ui.Select):
    def __init__(self, parent: "ModulePunishmentView"):
        self.parent_view = parent
        options = [discord.SelectOption(label="Use server default", value="__default__")]
        options += [discord.SelectOption(label=PUNISHMENT_LABELS[key], value=key) for key in PUNISHMENT_ORDER]
        super().__init__(placeholder="Select punishment override…", options=options, min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction):
        value = None if self.values[0] == "__default__" else self.values[0]
        set_module_punishment(self.parent_view.guild_id, self.parent_view.module_key, value)
        await interaction.response.edit_message(
            content=f"✅ Punishment override for **{MODULE_DEFS[self.parent_view.module_key]['label']}** updated.",
            view=None,
        )


class ModulePunishmentView(BasePanelView):
    def __init__(self, cog, guild_id, module_key):
        super().__init__(cog, guild_id, timeout=120)
        self.module_key = module_key
        self.add_item(ModulePunishmentSelect(self))


class WhitelistAddSelect(discord.ui.UserSelect):
    def __init__(self, parent):
        self.parent_view = parent
        super().__init__(placeholder="➕ Add member(s) to the whitelist…", min_values=1, max_values=5)

    async def callback(self, interaction: discord.Interaction):
        for member in self.values:
            add_whitelist(self.parent_view.guild_id, member.id, interaction.user.id)
        names = ", ".join(str(m) for m in self.values)
        await interaction.response.edit_message(content=f"✅ Added to whitelist: {names}", view=self.parent_view)


class WhitelistRemoveSelect(discord.ui.UserSelect):
    def __init__(self, parent):
        self.parent_view = parent
        super().__init__(placeholder="➖ Remove member(s) from the whitelist…", min_values=1, max_values=10)

    async def callback(self, interaction: discord.Interaction):
        for member in self.values:
            remove_whitelist(self.parent_view.guild_id, member.id)
        names = ", ".join(str(m) for m in self.values)
        await interaction.response.edit_message(content=f"✅ Removed from whitelist: {names}", view=self.parent_view)


class WhitelistRoleAddSelect(discord.ui.RoleSelect):
    def __init__(self, parent):
        self.parent_view = parent
        super().__init__(placeholder="➕ Add role(s) to the whitelist…", min_values=1, max_values=5)

    async def callback(self, interaction: discord.Interaction):
        for role in self.values:
            add_whitelist_role(self.parent_view.guild_id, role.id, interaction.user.id)
        names = ", ".join(role.mention for role in self.values)
        await interaction.response.edit_message(content=f"✅ Added role(s) to whitelist: {names}", view=self.parent_view)


class WhitelistRoleRemoveSelect(discord.ui.RoleSelect):
    def __init__(self, parent):
        self.parent_view = parent
        super().__init__(placeholder="➖ Remove role(s) from the whitelist…", min_values=1, max_values=10)

    async def callback(self, interaction: discord.Interaction):
        for role in self.values:
            remove_whitelist_role(self.parent_view.guild_id, role.id)
        names = ", ".join(role.mention for role in self.values)
        await interaction.response.edit_message(content=f"✅ Removed role(s) from whitelist: {names}", view=self.parent_view)


class WhitelistManageView(BasePanelView):
    def __init__(self, cog, guild_id):
        super().__init__(cog, guild_id, timeout=180)
        self.add_item(WhitelistAddSelect(self))
        self.add_item(WhitelistRemoveSelect(self))
        self.add_item(WhitelistRoleAddSelect(self))
        self.add_item(WhitelistRoleRemoveSelect(self))


class ExtraOwnerAddSelect(discord.ui.UserSelect):
    def __init__(self, parent):
        self.parent_view = parent
        super().__init__(placeholder="➕ Grant ExtraOwner access…", min_values=1, max_values=3)

    async def callback(self, interaction: discord.Interaction):
        for member in self.values:
            add_extra_owner(self.parent_view.guild_id, member.id, interaction.user.id)
        names = ", ".join(str(m) for m in self.values)
        await interaction.response.edit_message(content=f"✅ Granted ExtraOwner access to: {names}", view=self.parent_view)


class ExtraOwnerRemoveSelect(discord.ui.UserSelect):
    def __init__(self, parent):
        self.parent_view = parent
        super().__init__(placeholder="➖ Revoke ExtraOwner access…", min_values=1, max_values=10)

    async def callback(self, interaction: discord.Interaction):
        for member in self.values:
            remove_extra_owner(self.parent_view.guild_id, member.id)
        names = ", ".join(str(m) for m in self.values)
        await interaction.response.edit_message(content=f"✅ Revoked ExtraOwner access from: {names}", view=self.parent_view)


class ExtraOwnerRoleAddSelect(discord.ui.RoleSelect):
    def __init__(self, parent):
        self.parent_view = parent
        super().__init__(placeholder="➕ Grant ExtraOwner access to role(s)…", min_values=1, max_values=3)

    async def callback(self, interaction: discord.Interaction):
        for role in self.values:
            add_extra_owner_role(self.parent_view.guild_id, role.id, interaction.user.id)
        names = ", ".join(role.mention for role in self.values)
        await interaction.response.edit_message(content=f"✅ Granted ExtraOwner access to role(s): {names}", view=self.parent_view)


class ExtraOwnerRoleRemoveSelect(discord.ui.RoleSelect):
    def __init__(self, parent):
        self.parent_view = parent
        super().__init__(placeholder="➖ Revoke ExtraOwner access from role(s)…", min_values=1, max_values=10)

    async def callback(self, interaction: discord.Interaction):
        for role in self.values:
            remove_extra_owner_role(self.parent_view.guild_id, role.id)
        names = ", ".join(role.mention for role in self.values)
        await interaction.response.edit_message(content=f"✅ Revoked ExtraOwner access from role(s): {names}", view=self.parent_view)


class ExtraOwnerManageView(BasePanelView):
    def __init__(self, cog, guild_id):
        super().__init__(cog, guild_id, timeout=180)
        self.add_item(ExtraOwnerAddSelect(self))
        self.add_item(ExtraOwnerRemoveSelect(self))
        self.add_item(ExtraOwnerRoleAddSelect(self))
        self.add_item(ExtraOwnerRoleRemoveSelect(self))


class ThresholdModal(discord.ui.Modal):
    def __init__(self, guild_id, module_key, current_count, current_seconds):
        super().__init__(title=f"Threshold — {MODULE_DEFS[module_key]['label'][:35]}")
        self.guild_id = guild_id
        self.module_key = module_key
        self.count_input = discord.ui.TextInput(
            label="Trigger count", placeholder="e.g. 3", default=str(current_count), max_length=3, required=True,
        )
        self.seconds_input = discord.ui.TextInput(
            label="Time window (seconds)", placeholder="e.g. 10", default=str(current_seconds), max_length=5, required=True,
        )
        self.add_item(self.count_input)
        self.add_item(self.seconds_input)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            count = max(1, min(50, int(str(self.count_input.value).strip())))
            seconds = max(1, min(3600, int(str(self.seconds_input.value).strip())))
        except ValueError:
            await interaction.response.send_message("Please enter whole numbers only.", ephemeral=True)
            return
        set_module_threshold(self.guild_id, self.module_key, count, seconds)
        await interaction.response.send_message(
            f"✅ **{MODULE_DEFS[self.module_key]['label']}** now triggers after **{count}** action(s) "
            f"within **{seconds}s**. Reopen the category menu to see it reflected.",
            ephemeral=True,
        )


# ============================================================
# EXTENSION SETUP
# ============================================================

antinuke_group = app_commands.Group(
    name="antinuke",
    description="Veyro Security Control Center — anti-nuke protection.",
    guild_only=True,
)


async def get_cog(interaction: discord.Interaction):
    cog: VeyroAntiNuke | None = interaction.client.get_cog("VeyroAntiNuke")
    if cog is None:
        await interaction.response.send_message(
            "The Veyro Anti-Nuke module is not loaded.", ephemeral=True
        )
    return cog


@antinuke_group.command(name="panel", description="Open the Veyro Security Control Center.")
async def antinuke_panel(interaction: discord.Interaction):
    cog = await get_cog(interaction)
    if cog is None:
        return
    await cog.do_panel(interaction)


@antinuke_group.command(name="status", description="Quick overview of Veyro's anti-nuke protection.")
async def antinuke_status(interaction: discord.Interaction):
    cog = await get_cog(interaction)
    if cog is None:
        return
    await cog.do_status(interaction)


@antinuke_group.command(name="logs", description="Show the most recent anti-nuke incidents.")
@app_commands.describe(amount="How many incidents to show (max 25).")
async def antinuke_logs(interaction: discord.Interaction, amount: app_commands.Range[int, 1, 25] = 10):
    cog = await get_cog(interaction)
    if cog is None:
        return
    await cog.do_logs(interaction, amount)


@antinuke_group.command(
    name="restore",
    description="Restore roles Veyro stripped from a user by mistake (false positive).",
)
@app_commands.describe(user="The member whose stripped roles should be restored.")
async def antinuke_restore(interaction: discord.Interaction, user: discord.Member):
    cog = await get_cog(interaction)
    if cog is None:
        return
    await cog.do_restore(interaction, user)


async def setup(bot):
    await bot.add_cog(VeyroAntiNuke(bot))
    bot.tree.add_command(antinuke_group, override=True)
