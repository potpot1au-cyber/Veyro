# commands/leveling.py
# VEXOR / MIKURY - COLLECTION-BASED LEVELING SYSTEM
# discord.py 2.x

import os
import asyncio
import random
import sqlite3
import logging
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

log = logging.getLogger("leveling")

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")

MAX_LEVEL = 100
MILESTONES = list(range(5, 101, 5))

DEFAULT_XP_MIN = 15
DEFAULT_XP_MAX = 25
DEFAULT_COOLDOWN = 60

LEADERBOARD_LIMIT = 6

COLLECTIONS = {
    "normal": {
        "label": "Normal",
        "roles": {
            5: "Initiate",
            10: "Apprentice",
            15: "Dark Disciple",
            20: "Shadow Hunter",
            25: "Soul Reaper",
            30: "Abyss Knight",
            35: "Demon Slayer",
            40: "Arcane Master",
            45: "Phantom King",
            50: "Eternal Knight",
            55: "Void King",
            60: "Spectral Lord",
            65: "Void Walker",
            70: "Necromancer",
            75: "Eternal",
            80: "Shadow Lord",
            85: "Ascended",
            90: "Celestial God",
            95: "Supreme God",
            100: "Supreme Overlord",
        },
        "colors": [
            0x8E9AAF, 0x6C8EBF, 0x526D9B, 0x345995, 0x5A4FCF,
            0x7047A3, 0x8E44AD, 0x9B59B6, 0x7D3C98, 0x6C3483,
            0x512E5F, 0x7B241C, 0x922B21, 0xB03A2E, 0xC0392B,
            0xD35400, 0xB7950B, 0xD4AC0D, 0xF1C40F, 0xF7DC6F,
        ],
    },
    "christmas": {
        "label": "Christmas",
        "roles": {
            5: "Snowflake",
            10: "Frost Apprentice",
            15: "Candy Guardian",
            20: "Winter Knight",
            25: "Ice Reaper",
            30: "Snowstorm Warrior",
            35: "North Pole Guardian",
            40: "Frozen Sorcerer",
            45: "Yule Phantom",
            50: "Winter King",
            55: "Frost Emperor",
            60: "Blizzard Lord",
            65: "Arctic Overlord",
            70: "Eternal Snowfall",
            75: "Ice Monarch",
            80: "Christmas Sovereign",
            85: "Celestial Frost",
            90: "Winter Deity",
            95: "Supreme Snow God",
            100: "Eternal Christmas King",
        },
        "colors": [
            0xDDEEFF, 0xBDE0FE, 0xA2D2FF, 0x70C1B3, 0x2A9D8F,
            0x1D7874, 0x167D55, 0x146B3A, 0x0B6E4F, 0x087F5B,
            0xC0392B, 0xB22222, 0xD62828, 0xE63946, 0xF4A261,
            0xE76F51, 0xD4AC0D, 0xE9C46A, 0xF1DCA7, 0xFFFFFF,
        ],
    },
    "halloween": {
        "label": "Halloween",
        "roles": {
            5: "Lost Soul",
            10: "Grave Walker",
            15: "Pumpkin Stalker",
            20: "Haunted Knight",
            25: "Bone Reaper",
            30: "Shadow Witch",
            35: "Demon Hunter",
            40: "Phantom Sorcerer",
            45: "Cursed Monarch",
            50: "Nightmare King",
            55: "Blood Moon Lord",
            60: "Spectral Emperor",
            65: "Abyss Walker",
            70: "Dread Necromancer",
            75: "Eternal Phantom",
            80: "Shadow Sovereign",
            85: "Cursed Ascendant",
            90: "Demon Deity",
            95: "Supreme Nightmare",
            100: "Halloween Overlord",
        },
        "colors": [
            0x777777, 0x595959, 0x4B0082, 0x6A0DAD, 0x800080,
            0x8A2BE2, 0x9932CC, 0x9400D3, 0x551A8B, 0x4B0082,
            0x8B0000, 0xA30000, 0xB22222, 0xC0392B, 0xD35400,
            0xE67E22, 0xF39C12, 0xFF7518, 0xFF4500, 0xFFD700,
        ],
    },
}


# =========================================================
# DATABASE + SAFE MIGRATION
# =========================================================

class _ManagedConnection(sqlite3.Connection):
    """
    Behaves exactly like a normal sqlite3 connection used in a `with` block
    (commit on success, rollback on error) but ALSO closes the handle on exit.

    The plain sqlite3 context manager never closes the connection, which
    leaks file handles on a busy bot sharing one database file with several
    other extensions.
    """

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect_db():
    # timeout: other extensions and main.py share this database file, so wait
    # a little longer for a lock instead of failing with "database is locked".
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
            CREATE TABLE IF NOT EXISTS levels (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                xp INTEGER NOT NULL DEFAULT 0,
                level INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS level_config (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                xp_min INTEGER NOT NULL DEFAULT 15,
                xp_max INTEGER NOT NULL DEFAULT 25,
                cooldown INTEGER NOT NULL DEFAULT 60,
                announce_channel_id INTEGER
            )
        """)

        # Migration: add personal leaderboard rank setting.
        config_columns = {
            row["name"]
            for row in db.execute("PRAGMA table_info(level_config)")
        }

        if "show_personal_rank" not in config_columns:
            db.execute("""
                ALTER TABLE level_config
                ADD COLUMN show_personal_rank INTEGER NOT NULL DEFAULT 1
            """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS level_channels (
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, channel_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS level_live_leaderboards (
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER NOT NULL,
                message_id INTEGER
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS level_collection_roles (
                guild_id INTEGER NOT NULL,
                collection TEXT NOT NULL,
                level INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, collection, level),
                UNIQUE (guild_id, collection, role_id)
            )
        """)

        # Preserve old role mappings.
        old_table = db.execute("""
            SELECT name FROM sqlite_master
            WHERE type='table' AND name='level_roles'
        """).fetchone()

        if old_table:
            columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(level_roles)")
            }

            if {"guild_id", "level", "role_id"}.issubset(columns):
                db.execute("""
                    INSERT OR IGNORE INTO level_collection_roles
                    (guild_id, collection, level, role_id)
                    SELECT guild_id, 'normal', level, role_id
                    FROM level_roles
                """)

        db.commit()


def get_config(guild_id):
    with connect_db() as db:
        db.execute(
            "INSERT OR IGNORE INTO level_config (guild_id) VALUES (?)",
            (guild_id,),
        )
        db.commit()

        return db.execute(
            "SELECT * FROM level_config WHERE guild_id=?",
            (guild_id,),
        ).fetchone()


def get_user(guild_id, user_id):
    with connect_db() as db:
        db.execute("""
            INSERT OR IGNORE INTO levels (guild_id, user_id, xp, level)
            VALUES (?, ?, 0, 0)
        """, (guild_id, user_id))

        db.commit()

        return db.execute("""
            SELECT * FROM levels
            WHERE guild_id=? AND user_id=?
        """, (guild_id, user_id)).fetchone()


def save_user(guild_id, user_id, xp, level):
    with connect_db() as db:
        db.execute("""
            INSERT INTO levels (guild_id, user_id, xp, level)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id)
            DO UPDATE SET
                xp=excluded.xp,
                level=excluded.level
        """, (guild_id, user_id, xp, level))

        db.commit()


def get_live_leaderboard(guild_id):
    with connect_db() as db:
        return db.execute("""
            SELECT channel_id, message_id
            FROM level_live_leaderboards
            WHERE guild_id=?
        """, (guild_id,)).fetchone()


def set_live_leaderboard(guild_id, channel_id, message_id=None):
    with connect_db() as db:
        db.execute("""
            INSERT INTO level_live_leaderboards
            (guild_id, channel_id, message_id)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                channel_id=excluded.channel_id,
                message_id=excluded.message_id
        """, (guild_id, channel_id, message_id))

        db.commit()


def update_live_leaderboard_message_id(guild_id, message_id):
    with connect_db() as db:
        db.execute("""
            UPDATE level_live_leaderboards
            SET message_id=?
            WHERE guild_id=?
        """, (message_id, guild_id))

        db.commit()


def clear_live_leaderboard(guild_id):
    with connect_db() as db:
        db.execute("""
            DELETE FROM level_live_leaderboards
            WHERE guild_id=?
        """, (guild_id,))

        db.commit()


def get_collection_roles(guild_id, collection):
    with connect_db() as db:
        rows = db.execute("""
            SELECT level, role_id
            FROM level_collection_roles
            WHERE guild_id=? AND collection=?
            ORDER BY level ASC
        """, (guild_id, collection)).fetchall()

    return {
        int(row["level"]): int(row["role_id"])
        for row in rows
    }


def get_all_collection_roles(guild_id):
    with connect_db() as db:
        return db.execute("""
            SELECT collection, level, role_id
            FROM level_collection_roles
            WHERE guild_id=?
        """, (guild_id,)).fetchall()


def save_collection_role(guild_id, collection, level, role_id):
    with connect_db() as db:
        db.execute("""
            INSERT INTO level_collection_roles
            (guild_id, collection, level, role_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, collection, level)
            DO UPDATE SET role_id=excluded.role_id
        """, (guild_id, collection, level, role_id))

        db.commit()


def remove_collection_role_mapping(guild_id, collection, level):
    with connect_db() as db:
        db.execute("""
            DELETE FROM level_collection_roles
            WHERE guild_id=? AND collection=? AND level=?
        """, (guild_id, collection, level))

        db.commit()


def remove_collection_mappings(guild_id, collection):
    with connect_db() as db:
        db.execute("""
            DELETE FROM level_collection_roles
            WHERE guild_id=? AND collection=?
        """, (guild_id, collection))

        db.commit()


# =========================================================
# XP CALCULATIONS
# =========================================================

def xp_required(level):
    return 100 * (level + 1)


def calculate_level(total_xp):
    level = 0
    remaining = max(0, int(total_xp))

    while level < MAX_LEVEL:
        needed = xp_required(level)

        if remaining < needed:
            break

        remaining -= needed
        level += 1

    return level, remaining, xp_required(level)


def progress_bar(current, needed, length=12):
    if needed <= 0:
        return "█" * length

    filled = max(
        0,
        min(length, int(current / needed * length))
    )

    return "█" * filled + "░" * (length - filled)


def make_embed(
    title,
    description=None,
    color=discord.Color.blurple(),
):
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=datetime.now(timezone.utc),
    )

    embed.set_footer(text="VEXOR • LEVELING SYSTEM")
    return embed


# =========================================================
# SAFE CHANNEL RESOLUTION
# =========================================================
#
# Why this exists:
# A discord.ui.ChannelSelect does NOT hand back real channel objects. Its
# `.values` are lightweight `AppCommandChannel` / `AppCommandThread` data
# objects (id, name, type, mention...). They have no `permissions_for()`,
# `send()`, `fetch_message()` etc., which caused:
#     AttributeError: 'AppCommandChannel' object has no attribute 'permissions_for'
# The selected value must be resolved to the real guild channel first.

LIVE_LEADERBOARD_REQUIRED_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
    ("read_message_history", "Read Message History"),
)


async def resolve_guild_text_channel(guild, selected):
    """
    Resolve a ChannelSelect value (or any object with an `id`) into a real
    `discord.TextChannel` that belongs to `guild`.

    Returns (channel, error_message). Exactly one of the two is None.
    """

    if guild is None:
        return None, "This can only be used inside a server."

    channel_id = getattr(selected, "id", None)

    if channel_id is None:
        return None, "I could not read that channel selection. Please try again."

    channel = guild.get_channel(int(channel_id))

    if channel is None:
        # Not cached: ask Discord. This also detects deleted channels.
        try:
            channel = await guild.fetch_channel(int(channel_id))

        except discord.NotFound:
            return None, "That channel no longer exists."

        except discord.Forbidden:
            return None, "I don't have access to that channel."

        except discord.HTTPException:
            log.exception("Could not fetch channel %s", channel_id)
            return None, "Discord couldn't load that channel. Please try again."

    if channel.guild.id != guild.id:
        return None, "That channel does not belong to this server."

    if not isinstance(channel, discord.TextChannel):
        return None, "Please choose a standard text channel."

    return channel, None


def missing_live_leaderboard_permissions(channel, me):
    """Names of the permissions the bot lacks in `channel` (empty = all good)."""

    if me is None:
        return ["View Channel"]

    permissions = channel.permissions_for(me)

    return [
        label
        for attribute, label in LIVE_LEADERBOARD_REQUIRED_PERMISSIONS
        if not getattr(permissions, attribute, False)
    ]


# =========================================================
# ROLE PERMISSIONS + ORDERING
# =========================================================

def bot_can_manage_roles(guild):
    me = guild.me

    if me is None:
        return False, "I could not find my bot member in this server."

    if not me.guild_permissions.manage_roles:
        return False, "I need the **Manage Roles** permission."

    return True, None


async def reorder_collection_roles(guild, collection):
    allowed, error = bot_can_manage_roles(guild)

    if not allowed:
        return False, error

    mappings = get_collection_roles(guild.id, collection)
    entries = []

    for level, role_id in mappings.items():
        role = guild.get_role(role_id)

        if role is None:
            continue

        if role.managed:
            return False, f"`{role.name}` is managed by an integration."

        if role >= guild.me.top_role:
            return False, (
                f"`{role.name}` is at or above my highest role. "
                "Move my bot role above every generated role."
            )

        entries.append((level, role))

    if len(entries) < 2:
        return False, "At least two registered roles are needed to reorder."

    slots = sorted(role.position for _, role in entries)

    entries.sort(key=lambda item: item[0])

    positions = {
        role: position
        for (_, role), position in zip(entries, slots)
    }

    try:
        await guild.edit_role_positions(
            positions=positions,
            reason=f"Organize {collection} leveling roles: LVL 100 to LVL 5",
        )

        return True, (
            f"Organized **{len(entries)} {COLLECTIONS[collection]['label']} roles**.\n"
            "LVL 100 is highest; LVL 5 is lowest."
        )

    except discord.Forbidden:
        return False, (
            "Discord returned **50013 Missing Permissions**. "
            "Check Manage Roles, role hierarchy, and whether any role is managed."
        )

    except discord.HTTPException as exc:
        log.exception("Role ordering failed")
        return False, f"Discord API error: `{exc}`"


# =========================================================
# ROLE GENERATION
# =========================================================

async def generate_collection(guild, collection):
    if collection not in COLLECTIONS:
        return False, "Unknown role collection."

    allowed, error = bot_can_manage_roles(guild)

    if not allowed:
        return False, error

    config = COLLECTIONS[collection]
    mappings = get_collection_roles(guild.id, collection)

    created = 0
    reused = 0

    for level in MILESTONES:
        role = (
            guild.get_role(mappings.get(level))
            if mappings.get(level)
            else None
        )

        expected_name = f"LVL {level} | {config['roles'][level]}"

        if role is None:
            role = discord.utils.get(
                guild.roles,
                name=expected_name,
            )

        if role is None and collection == "normal":
            role = discord.utils.get(
                guild.roles,
                name=f"LVL {level}",
            )

        if role is not None:
            if role.managed:
                return False, f"`{role.name}` is integration-managed."

            if role >= guild.me.top_role:
                return False, (
                    f"`{role.name}` is at or above my highest role. "
                    "Move my bot role above it before generating."
                )

            try:
                if role.name != expected_name:
                    await role.edit(
                        name=expected_name,
                        reason=f"Update {config['label']} leveling role name",
                    )

            except discord.Forbidden:
                return False, f"Discord won't let me rename `{role.name}`."

            except discord.HTTPException as exc:
                return False, f"Could not rename `{role.name}`: `{exc}`"

            save_collection_role(
                guild.id,
                collection,
                level,
                role.id,
            )

            reused += 1
            continue

        color = discord.Color(
            config["colors"][MILESTONES.index(level)]
        )

        try:
            role = await guild.create_role(
                name=expected_name,
                colour=color,
                hoist=False,
                mentionable=False,
                reason=f"Generate {config['label']} leveling roles",
            )

            save_collection_role(
                guild.id,
                collection,
                level,
                role.id,
            )

            created += 1

        except discord.Forbidden:
            return False, (
                f"Discord denied role creation at LVL {level}. "
                "Check Manage Roles and bot role hierarchy."
            )

        except discord.HTTPException as exc:
            log.exception("Role creation failed")
            return False, f"Could not create LVL {level}: `{exc}`"

    try:
        await guild.fetch_roles()
    except discord.HTTPException:
        pass

    ordered, order_message = await reorder_collection_roles(
        guild,
        collection,
    )

    summary = (
        f"**{config['label']} collection**\n"
        f"Created: **{created}**\n"
        f"Reused/updated: **{reused}**\n"
        f"Total: **20 milestones**\n\n"
    )

    if ordered:
        return True, summary + order_message

    return False, summary + f"Roles generated, but ordering failed:\n{order_message}"


# =========================================================
# REWARD ASSIGNMENT
# =========================================================

async def sync_member_rewards(member, level):
    allowed, error = bot_can_manage_roles(member.guild)

    if not allowed:
        log.warning(error)
        return

    roles_to_add = []
    bot_top = member.guild.me.top_role

    for row in get_all_collection_roles(member.guild.id):
        if level < int(row["level"]):
            continue

        role = member.guild.get_role(int(row["role_id"]))

        if role is None or role.managed or role >= bot_top:
            continue

        if role not in member.roles:
            roles_to_add.append(role)

    if not roles_to_add:
        return

    for start in range(0, len(roles_to_add), 10):
        batch = roles_to_add[start:start + 10]

        try:
            await member.add_roles(
                *batch,
                reason=f"Level {level} milestone rewards",
            )

        except discord.Forbidden:
            log.error("Missing permissions assigning level rewards.")
            return

        except discord.HTTPException:
            log.exception("Could not assign one reward batch.")
            return


# =========================================================
# CONFIRMATION VIEWS
# =========================================================

class ConfirmCollectionDelete(discord.ui.View):
    def __init__(self, guild_id, collection, requested_by):
        super().__init__(timeout=60)

        self.guild_id = guild_id
        self.collection = collection
        self.requested_by = requested_by

    async def interaction_check(self, interaction):
        if interaction.user.id != self.requested_by:
            await interaction.response.send_message(
                "Only the administrator who opened this confirmation can use it.",
                ephemeral=True,
            )
            return False

        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "You need Manage Server permission.",
                ephemeral=True,
            )
            return False

        return True

    @discord.ui.button(
        label="Confirm deletion",
        style=discord.ButtonStyle.danger,
        emoji="🗑️",
    )
    async def confirm(self, interaction, button):
        guild = interaction.guild
        collection = self.collection

        roles = get_collection_roles(guild.id, collection)
        role_objects = []

        for role_id in roles.values():
            role = guild.get_role(role_id)

            if role:
                if role.managed:
                    return await interaction.response.send_message(
                        f"`{role.name}` is managed and cannot be deleted.",
                        ephemeral=True,
                    )

                if role >= guild.me.top_role:
                    return await interaction.response.send_message(
                        f"`{role.name}` is above my manageable hierarchy.",
                        ephemeral=True,
                    )

                role_objects.append(role)

        await interaction.response.defer(ephemeral=True)

        deleted = 0
        failures = []

        for role in role_objects:
            try:
                await role.delete(
                    reason=f"Admin deleted {collection} leveling collection"
                )

                deleted += 1

            except discord.Forbidden:
                failures.append(f"{role.name}: missing permissions")

            except discord.HTTPException as exc:
                failures.append(f"{role.name}: {exc}")

        for level, role_id in roles.items():
            if guild.get_role(role_id) is None:
                remove_collection_role_mapping(
                    guild.id,
                    collection,
                    level,
                )

        message = (
            f"Deleted **{deleted}** "
            f"{COLLECTIONS[collection]['label']} roles."
        )

        if failures:
            message += "\n\n**Not deleted:**\n" + "\n".join(failures[:8])

        await interaction.followup.send(
            embed=make_embed(
                "COLLECTION DELETION RESULT",
                message,
                discord.Color.orange(),
            ),
            ephemeral=True,
        )

        self.stop()

    @discord.ui.button(
        label="Cancel",
        style=discord.ButtonStyle.secondary,
    )
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(
            content="Deletion cancelled. No roles were deleted.",
            embed=None,
            view=None,
        )

        self.stop()


class ConfirmSingleRoleDelete(discord.ui.View):
    def __init__(self, collection, level, role_id, requested_by):
        super().__init__(timeout=60)

        self.collection = collection
        self.level = level
        self.role_id = role_id
        self.requested_by = requested_by

    async def interaction_check(self, interaction):
        if interaction.user.id != self.requested_by:
            await interaction.response.send_message(
                "Only the administrator who opened this confirmation can use it.",
                ephemeral=True,
            )
            return False

        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "You need Manage Server permission.",
                ephemeral=True,
            )
            return False

        return True

    @discord.ui.button(
        label="Delete role",
        style=discord.ButtonStyle.danger,
        emoji="🗑️",
    )
    async def confirm(self, interaction, button):
        guild = interaction.guild
        role = guild.get_role(self.role_id)

        if role is None:
            remove_collection_role_mapping(
                guild.id,
                self.collection,
                self.level,
            )

            return await interaction.response.edit_message(
                content="That role no longer exists. Its mapping was cleaned up.",
                embed=None,
                view=None,
            )

        if role.managed or role >= guild.me.top_role:
            return await interaction.response.send_message(
                "I cannot delete that role because it is managed or above my role.",
                ephemeral=True,
            )

        try:
            await role.delete(
                reason="Administrator deleted a leveling milestone role"
            )

            remove_collection_role_mapping(
                guild.id,
                self.collection,
                self.level,
            )

            await interaction.response.edit_message(
                content=(
                    f"Deleted **{role.name}**. "
                    "Members who had it have lost that role."
                ),
                embed=None,
                view=None,
            )

        except discord.Forbidden:
            await interaction.response.send_message(
                "Discord denied the deletion (50013 Missing Permissions).",
                ephemeral=True,
            )

        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord API error: `{exc}`",
                ephemeral=True,
            )

        self.stop()

    @discord.ui.button(
        label="Cancel",
        style=discord.ButtonStyle.secondary,
    )
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(
            content="Deletion cancelled. No role was deleted.",
            embed=None,
            view=None,
        )

        self.stop()


# =========================================================
# COLLECTION SELECT MENUS
# =========================================================

class GenerateCollectionSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(
                label=data["label"],
                value=key,
                description=f"Generate 20 {data['label']} milestone roles",
                emoji={
                    "normal": "⚔️",
                    "christmas": "❄️",
                    "halloween": "🎃",
                }[key],
            )
            for key, data in COLLECTIONS.items()
        ]

        super().__init__(
            placeholder="Choose a collection to generate...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction):
        if not interaction.user.guild_permissions.manage_guild:
            return await interaction.response.send_message(
                "You need Manage Server permission.",
                ephemeral=True,
            )

        collection = self.values[0]

        await interaction.response.defer(ephemeral=True)

        success, message = await generate_collection(
            interaction.guild,
            collection,
        )

        await interaction.followup.send(
            embed=make_embed(
                "ROLE GENERATOR",
                message,
                discord.Color.green() if success else discord.Color.red(),
            ),
            ephemeral=True,
        )


class DeleteCollectionSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(
                label=data["label"],
                value=key,
                description=f"Delete only the {data['label']} collection",
                emoji={
                    "normal": "⚔️",
                    "christmas": "❄️",
                    "halloween": "🎃",
                }[key],
            )
            for key, data in COLLECTIONS.items()
        ]

        super().__init__(
            placeholder="Choose a collection to delete...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction):
        if not interaction.user.guild_permissions.manage_guild:
            return await interaction.response.send_message(
                "You need Manage Server permission.",
                ephemeral=True,
            )

        collection = self.values[0]
        roles = get_collection_roles(interaction.guild.id, collection)

        existing = [
            interaction.guild.get_role(role_id)
            for role_id in roles.values()
        ]

        existing = [role for role in existing if role is not None]

        if not existing:
            return await interaction.response.send_message(
                "There are no registered roles in that collection.",
                ephemeral=True,
            )

        warning = (
            f"You are about to delete **{len(existing)} roles** from the "
            f"**{COLLECTIONS[collection]['label']}** collection.\n\n"
            "Deleting Discord roles removes them from every member who has them. "
            "This cannot be undone."
        )

        await interaction.response.send_message(
            embed=make_embed(
                "CONFIRM COLLECTION DELETION",
                warning,
                discord.Color.red(),
            ),
            view=ConfirmCollectionDelete(
                interaction.guild.id,
                collection,
                interaction.user.id,
            ),
            ephemeral=True,
        )


class IndividualDeleteCollectionSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(
                label=data["label"],
                value=key,
                emoji={
                    "normal": "⚔️",
                    "christmas": "❄️",
                    "halloween": "🎃",
                }[key],
            )
            for key, data in COLLECTIONS.items()
        ]

        super().__init__(
            placeholder="Choose collection for individual deletion...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction):
        if not interaction.user.guild_permissions.manage_guild:
            return await interaction.response.send_message(
                "You need Manage Server permission.",
                ephemeral=True,
            )

        collection = self.values[0]
        mappings = get_collection_roles(
            interaction.guild.id,
            collection,
        )

        options = []

        for level in sorted(mappings):
            role = interaction.guild.get_role(mappings[level])

            if role:
                # .get(): roles migrated from the legacy `level_roles` table
                # may use a level that isn't one of the 20 themed milestones.
                themed_name = COLLECTIONS[collection]["roles"].get(level)

                options.append(
                    discord.SelectOption(
                        label=(
                            f"LVL {level} | {themed_name}"
                            if themed_name
                            else f"LVL {level}"
                        ),
                        value=str(level),
                        description=role.name[:100],
                    )
                )

        if not options:
            return await interaction.response.send_message(
                "No registered roles were found in that collection.",
                ephemeral=True,
            )

        view = IndividualRoleSelectView(
            collection,
            options,
            interaction.user.id,
        )

        await interaction.response.send_message(
            "Choose the individual milestone role to delete:",
            view=view,
            ephemeral=True,
        )


class IndividualRoleSelect(discord.ui.Select):
    def __init__(self, collection, options, requested_by):
        self.collection = collection
        self.requested_by = requested_by

        super().__init__(
            placeholder="Select one milestone role...",
            min_values=1,
            max_values=1,
            options=options[:25],
        )

    async def callback(self, interaction):
        if interaction.user.id != self.requested_by:
            return await interaction.response.send_message(
                "Only the administrator who opened this menu can use it.",
                ephemeral=True,
            )

        level = int(self.values[0])

        role_id = get_collection_roles(
            interaction.guild.id,
            self.collection,
        ).get(level)

        role = (
            interaction.guild.get_role(role_id)
            if role_id
            else None
        )

        if role is None:
            remove_collection_role_mapping(
                interaction.guild.id,
                self.collection,
                level,
            )

            return await interaction.response.send_message(
                "That role no longer exists; its mapping was cleaned up.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            embed=make_embed(
                "CONFIRM ROLE DELETION",
                f"Delete **{role.name}**?\n\n"
                "This removes the role from every member who has it.",
                discord.Color.red(),
            ),
            view=ConfirmSingleRoleDelete(
                self.collection,
                level,
                role.id,
                interaction.user.id,
            ),
            ephemeral=True,
        )


class IndividualRoleSelectView(discord.ui.View):
    def __init__(self, collection, options, requested_by):
        super().__init__(timeout=120)

        self.add_item(
            IndividualRoleSelect(
                collection,
                options,
                requested_by,
            )
        )


class GenerateCollectionView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.add_item(GenerateCollectionSelect())


class DeleteCollectionView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.add_item(DeleteCollectionSelect())


class IndividualDeleteView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.add_item(IndividualDeleteCollectionSelect())


# =========================================================
# MEMBER DASHBOARD
# =========================================================

class MemberDashboard(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=180)
        self.cog = cog

    @discord.ui.button(
        label="My Level",
        emoji="📊",
        style=discord.ButtonStyle.primary,
    )
    async def my_level(self, interaction, button):
        data = get_user(
            interaction.guild.id,
            interaction.user.id,
        )

        await interaction.response.edit_message(
            embed=self.cog.member_embed(interaction.user, data),
            view=self,
        )

    @discord.ui.button(
        label="Leaderboard",
        emoji="🏆",
        style=discord.ButtonStyle.secondary,
    )
    async def leaderboard(self, interaction, button):
        await interaction.response.edit_message(
            embed=self.cog.leaderboard_embed(
                interaction.guild,
                viewer=interaction.user,
            ),
            view=self,
        )

    @discord.ui.button(
        label="Rewards",
        emoji="🎁",
        style=discord.ButtonStyle.success,
    )
    async def rewards(self, interaction, button):
        lines = []

        for collection in COLLECTIONS:
            mappings = get_collection_roles(
                interaction.guild.id,
                collection,
            )

            lines.append(f"**{COLLECTIONS[collection]['label']}**")

            if not mappings:
                lines.append("_No roles generated yet._")
                continue

            for level in sorted(mappings):
                role = interaction.guild.get_role(mappings[level])

                lines.append(
                    f"LVL {level} — "
                    f"{role.mention if role else '`Missing role`'}"
                )

        await interaction.response.edit_message(
            embed=make_embed(
                "MILESTONE REWARDS",
                "\n".join(lines)[:4000],
                discord.Color.gold(),
            ),
            view=self,
        )


# =========================================================
# XP SETTINGS
# =========================================================

class XPModeSelect(discord.ui.Select):
    def __init__(self):
        super().__init__(
            placeholder="Choose XP system mode...",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label="Normal XP System",
                    value="normal",
                    description="Enable standard message XP and leveling",
                    emoji="📈",
                ),
                discord.SelectOption(
                    label="Disabled",
                    value="off",
                    description="Stop members from earning XP",
                    emoji="⏸️",
                ),
            ],
        )

    async def callback(self, interaction):
        enabled = 1 if self.values[0] == "normal" else 0

        # Make sure this guild has a config row before UPDATE-ing it.
        get_config(interaction.guild.id)

        with connect_db() as db:
            db.execute(
                "UPDATE level_config SET enabled=? WHERE guild_id=?",
                (enabled, interaction.guild.id),
            )

            db.commit()

        await interaction.response.edit_message(
            content=(
                "XP system: "
                f"**{'Normal XP System enabled' if enabled else 'Disabled'}**."
            ),
            view=None,
        )


class XPModeView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=90)
        self.add_item(XPModeSelect())


class XPConfigModal(discord.ui.Modal, title="Normal XP System Settings"):
    minimum = discord.ui.TextInput(
        label="Minimum XP per message",
        placeholder="15",
        default="15",
        max_length=3,
    )

    maximum = discord.ui.TextInput(
        label="Maximum XP per message",
        placeholder="25",
        default="25",
        max_length=3,
    )

    cooldown = discord.ui.TextInput(
        label="Cooldown in seconds",
        placeholder="60",
        default="60",
        max_length=4,
    )

    async def on_submit(self, interaction):
        try:
            minimum = int(self.minimum.value)
            maximum = int(self.maximum.value)
            cooldown = int(self.cooldown.value)

            if not (
                1 <= minimum <= 500
                and 1 <= maximum <= 500
                and minimum <= maximum
                and 5 <= cooldown <= 3600
            ):
                raise ValueError

        except ValueError:
            return await interaction.response.send_message(
                "Use XP values from 1–500, minimum no greater than maximum, "
                "and cooldown from 5–3600 seconds.",
                ephemeral=True,
            )

        with connect_db() as db:
            db.execute("""
                UPDATE level_config
                SET enabled=1, xp_min=?, xp_max=?, cooldown=?
                WHERE guild_id=?
            """, (
                minimum,
                maximum,
                cooldown,
                interaction.guild.id,
            ))

            db.commit()

        await interaction.response.send_message(
            f"Normal XP System enabled. **{minimum}–{maximum} XP**, "
            f"**{cooldown}s cooldown**.",
            ephemeral=True,
        )


class ExcludedChannelSelect(discord.ui.ChannelSelect):
    def __init__(self):
        super().__init__(
            placeholder="Choose a channel to toggle XP exclusion...",
            min_values=1,
            max_values=1,
            channel_types=[discord.ChannelType.text],
        )

    async def callback(self, interaction):
        channel = self.values[0]

        with connect_db() as db:
            found = db.execute("""
                SELECT 1 FROM level_channels
                WHERE guild_id=? AND channel_id=?
            """, (
                interaction.guild.id,
                channel.id,
            )).fetchone()

            if found:
                db.execute("""
                    DELETE FROM level_channels
                    WHERE guild_id=? AND channel_id=?
                """, (
                    interaction.guild.id,
                    channel.id,
                ))

                result = (
                    f"XP exclusion removed from {channel.mention}. "
                    "Members can earn XP there again."
                )

            else:
                db.execute("""
                    INSERT OR IGNORE INTO level_channels
                    (guild_id, channel_id)
                    VALUES (?, ?)
                """, (
                    interaction.guild.id,
                    channel.id,
                ))

                result = f"XP disabled in {channel.mention}."

            db.commit()

        await interaction.response.edit_message(
            content=result,
            view=None,
        )


class ExcludedChannelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.add_item(ExcludedChannelSelect())


class AnnouncementChannelSelect(discord.ui.ChannelSelect):
    def __init__(self):
        super().__init__(
            placeholder="Choose the level-up announcement channel...",
            min_values=1,
            max_values=1,
            channel_types=[discord.ChannelType.text],
        )

    async def callback(self, interaction):
        selected = self.values[0]

        # Resolve to the real channel so permissions can be inspected safely.
        channel, error = await resolve_guild_text_channel(
            interaction.guild,
            selected,
        )

        if error:
            return await interaction.response.send_message(
                error,
                ephemeral=True,
            )

        get_config(interaction.guild.id)

        with connect_db() as db:
            db.execute("""
                UPDATE level_config
                SET announce_channel_id=?
                WHERE guild_id=?
            """, (
                channel.id,
                interaction.guild.id,
            ))

            db.commit()

        message = (
            f"Level-up announcements will be sent to "
            f"{channel.mention}."
        )

        # The channel is still saved (same behaviour as before), but tell the
        # admin now if announcements would silently fail there.
        me = interaction.guild.me
        permissions = channel.permissions_for(me) if me else None

        if (
            permissions is None
            or not permissions.view_channel
            or not permissions.send_messages
            or not permissions.embed_links
        ):
            message += (
                "\n⚠️ I currently lack **View Channel / Send Messages / "
                "Embed Links** there, so announcements will fail until "
                "that is fixed."
            )

        await interaction.response.edit_message(
            content=message,
            view=None,
        )


class AnnouncementChannelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.add_item(AnnouncementChannelSelect())


# =========================================================
# LEADERBOARD SETTINGS - ADMIN HUB
# =========================================================

def leaderboard_settings_embed(guild):
    config = get_config(guild.id)
    settings = get_live_leaderboard(guild.id)

    channel = (
        guild.get_channel(int(settings["channel_id"]))
        if settings
        else None
    )

    rank_status = (
        "Enabled"
        if config["show_personal_rank"]
        else "Disabled"
    )

    if channel:
        live_status = channel.mention
    elif settings:
        live_status = (
            f"⚠️ Saved channel (`{settings['channel_id']}`) no longer exists.\n"
            "Select a new channel below."
        )
    else:
        live_status = "Not configured"

    embed = make_embed(
        "🏆 LEADERBOARD SETTINGS",
        "Configure the server leaderboard and personal ranking display.",
        discord.Color.gold(),
    )

    embed.add_field(
        name="LIVE LEADERBOARD",
        value=(
            f"{live_status}\n"
            f"The live board is a shared **Top {LEADERBOARD_LIMIT}** for "
            "everyone. Members are told to use `/lb` to see their "
            "own individual rank."
        ),
        inline=False,
    )

    embed.add_field(
        name="PERSONAL RANK",
        value=(
            f"**{rank_status}**\n"
            "When enabled, `/lb` shows each viewer's actual "
            "server position, including members outside the top 6."
        ),
        inline=False,
    )

    embed.add_field(
        name="DISPLAY",
        value=(
            f"Top **{LEADERBOARD_LIMIT}** members\n"
            "Rank is calculated using every member with earned XP."
        ),
        inline=False,
    )

    return embed


class LeaderboardChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, cog):
        self.cog = cog

        super().__init__(
            placeholder="Choose the live leaderboard channel...",
            min_values=1,
            max_values=1,
            channel_types=[discord.ChannelType.text],
        )

    async def callback(self, interaction):
        if interaction.guild is None:
            return await interaction.response.send_message(
                "Use this inside a server.",
                ephemeral=True,
            )

        if not interaction.user.guild_permissions.manage_guild:
            return await interaction.response.send_message(
                "You need Manage Server permission.",
                ephemeral=True,
            )

        # Acknowledge first: resolving may need an API call and posting the
        # board definitely does, and Discord only allows 3 seconds.
        await interaction.response.defer(ephemeral=True)

        # self.values[0] is an AppCommandChannel (plain data, no
        # permissions_for). Resolve it to the real guild channel first.
        channel, error = await resolve_guild_text_channel(
            interaction.guild,
            self.values[0],
        )

        if error:
            return await interaction.followup.send(
                error,
                ephemeral=True,
            )

        success, message = await self.cog.configure_live_leaderboard(
            interaction.guild,
            channel,
        )

        await interaction.followup.send(
            message,
            ephemeral=True,
        )

        # Keep the settings panel itself up to date.
        try:
            await interaction.edit_original_response(
                embed=leaderboard_settings_embed(interaction.guild),
                view=self.view,
            )

        except discord.HTTPException:
            pass


class LeaderboardSettingsView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=180)
        self.cog = cog

        self.add_item(
            LeaderboardChannelSelect(cog)
        )

    async def interaction_check(self, interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "You need Manage Server permission.",
                ephemeral=True,
            )
            return False

        return True

    @discord.ui.button(
        label="Toggle Personal Rank",
        emoji="🙋",
        style=discord.ButtonStyle.primary,
        row=1,
    )
    async def toggle_personal_rank(self, interaction, button):
        config = get_config(interaction.guild.id)

        new_value = (
            0 if config["show_personal_rank"] else 1
        )

        with connect_db() as db:
            db.execute("""
                UPDATE level_config
                SET show_personal_rank=?
                WHERE guild_id=?
            """, (
                new_value,
                interaction.guild.id,
            ))

            db.commit()

        await interaction.response.edit_message(
            embed=leaderboard_settings_embed(interaction.guild),
            view=self,
        )

    @discord.ui.button(
        label="Refresh Live Leaderboard",
        emoji="🔄",
        style=discord.ButtonStyle.success,
        row=1,
    )
    async def refresh_live(self, interaction, button):
        await interaction.response.defer(ephemeral=True)

        settings = get_live_leaderboard(interaction.guild.id)

        if not settings:
            return await interaction.followup.send(
                "No live leaderboard is configured yet. Select a channel first.",
                ephemeral=True,
            )

        refreshed = await self.cog.refresh_live_leaderboard(
            interaction.guild
        )

        if refreshed:
            await interaction.followup.send(
                "Live leaderboard refreshed.",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                "I couldn't update the live leaderboard. The saved channel may "
                "have been deleted, or I may be missing **View Channel / Send "
                "Messages / Embed Links / Read Message History** there. "
                "Select the channel again to repair it.",
                ephemeral=True,
            )

        try:
            await interaction.edit_original_response(
                embed=leaderboard_settings_embed(interaction.guild),
                view=self,
            )

        except discord.HTTPException:
            pass

    @discord.ui.button(
        label="Disable Live Leaderboard",
        emoji="🗑️",
        style=discord.ButtonStyle.danger,
        row=1,
    )
    async def disable_live(self, interaction, button):
        # Deleting the old message is a network call; acknowledge first.
        await interaction.response.defer(ephemeral=True)

        had_settings = await self.cog.disable_live_leaderboard(
            interaction.guild
        )

        try:
            await interaction.edit_original_response(
                embed=leaderboard_settings_embed(interaction.guild),
                view=self,
            )

        except discord.HTTPException:
            pass

        await interaction.followup.send(
            (
                "Live leaderboard disabled and its saved configuration removed."
                if had_settings
                else "No live leaderboard was configured."
            ),
            ephemeral=True,
        )


# =========================================================
# ADMIN DASHBOARD
# =========================================================

class AdminDashboard(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=240)
        self.cog = cog

    async def interaction_check(self, interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "You need Manage Server permission.",
                ephemeral=True,
            )
            return False

        return True

    @discord.ui.button(
        label="Generate Collection",
        emoji="⚙️",
        style=discord.ButtonStyle.success,
        row=0,
    )
    async def generate(self, interaction, button):
        await interaction.response.send_message(
            embed=make_embed(
                "ROLE GENERATOR",
                "Choose one collection. Only that collection will be generated.",
            ),
            view=GenerateCollectionView(),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Delete Collection",
        emoji="🗑️",
        style=discord.ButtonStyle.danger,
        row=0,
    )
    async def delete_collection(self, interaction, button):
        await interaction.response.send_message(
            embed=make_embed(
                "DELETE ROLE COLLECTION",
                "Choose which collection to delete. A confirmation is required.",
                discord.Color.red(),
            ),
            view=DeleteCollectionView(),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Delete One Role",
        emoji="➖",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def delete_one(self, interaction, button):
        await interaction.response.send_message(
            embed=make_embed(
                "DELETE INDIVIDUAL ROLE",
                "Choose a collection, then choose one milestone role.",
                discord.Color.orange(),
            ),
            view=IndividualDeleteView(),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Role Organizer",
        emoji="🔃",
        style=discord.ButtonStyle.primary,
        row=1,
    )
    async def organizer(self, interaction, button):
        options = [
            discord.SelectOption(
                label=data["label"],
                value=key,
            )
            for key, data in COLLECTIONS.items()
        ]

        view = ReorderCollectionView(options)

        await interaction.response.send_message(
            "Choose which collection to organize:",
            view=view,
            ephemeral=True,
        )

    @discord.ui.button(
        label="XP System",
        emoji="📈",
        style=discord.ButtonStyle.primary,
        row=2,
    )
    async def xp_mode(self, interaction, button):
        await interaction.response.send_message(
            "Choose the XP system mode:",
            view=XPModeView(),
            ephemeral=True,
        )

    @discord.ui.button(
        label="XP Settings",
        emoji="🎚️",
        style=discord.ButtonStyle.secondary,
        row=2,
    )
    async def xp_config(self, interaction, button):
        config = get_config(interaction.guild.id)

        modal = XPConfigModal()

        modal.minimum.default = str(config["xp_min"])
        modal.maximum.default = str(config["xp_max"])
        modal.cooldown.default = str(config["cooldown"])

        await interaction.response.send_modal(modal)

    @discord.ui.button(
        label="Excluded Channels",
        emoji="🚫",
        style=discord.ButtonStyle.secondary,
        row=3,
    )
    async def excluded_channels(self, interaction, button):
        with connect_db() as db:
            rows = db.execute("""
                SELECT channel_id
                FROM level_channels
                WHERE guild_id=?
            """, (interaction.guild.id,)).fetchall()

        channels = [
            interaction.guild.get_channel(row["channel_id"])
            for row in rows
        ]

        names = [
            channel.mention
            for channel in channels
            if channel
        ]

        description = (
            "Currently excluded: "
            + (", ".join(names) if names else "None")
        )

        await interaction.response.send_message(
            description
            + "\nSelect a channel to add/remove its XP exclusion:",
            view=ExcludedChannelView(),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Announcement Channel",
        emoji="📣",
        style=discord.ButtonStyle.secondary,
        row=3,
    )
    async def announcement_channel(self, interaction, button):
        await interaction.response.send_message(
            "Choose where level-up announcements should go:",
            view=AnnouncementChannelView(),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Leaderboard Settings",
        emoji="🏆",
        style=discord.ButtonStyle.primary,
        row=4,
    )
    async def leaderboard_settings(self, interaction, button):
        await interaction.response.send_message(
            embed=leaderboard_settings_embed(interaction.guild),
            view=LeaderboardSettingsView(self.cog),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Refresh Hub",
        emoji="🔄",
        style=discord.ButtonStyle.secondary,
        row=4,
    )
    async def refresh(self, interaction, button):
        await interaction.response.edit_message(
            embed=admin_hub_embed(interaction.guild),
            view=self,
        )


# =========================================================
# ROLE ORGANIZER SELECT
# =========================================================

class ReorderCollectionSelect(discord.ui.Select):
    def __init__(self, options):
        super().__init__(
            placeholder="Choose collection to organize...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction):
        collection = self.values[0]

        await interaction.response.defer(ephemeral=True)

        success, message = await reorder_collection_roles(
            interaction.guild,
            collection,
        )

        await interaction.followup.send(
            embed=make_embed(
                "ROLE ORGANIZER",
                message,
                discord.Color.green() if success else discord.Color.red(),
            ),
            ephemeral=True,
        )


class ReorderCollectionView(discord.ui.View):
    def __init__(self, options):
        super().__init__(timeout=120)
        self.add_item(ReorderCollectionSelect(options))


# =========================================================
# ADMIN HUB EMBED
# =========================================================

def admin_hub_embed(guild):
    descriptions = []

    for key, data in COLLECTIONS.items():
        count = len(get_collection_roles(guild.id, key))

        descriptions.append(
            f"{data['label']}: **{count}/20** roles registered"
        )

    config = get_config(guild.id)

    embed = make_embed(
        "LEVELING • ADMIN CONTROL",
        "Manage your XP system, themed role collections and leaderboard.",
        discord.Color.dark_purple(),
    )

    with connect_db() as db:
        excluded_rows = db.execute("""
            SELECT channel_id
            FROM level_channels
            WHERE guild_id=?
        """, (guild.id,)).fetchall()

    excluded_count = len(excluded_rows)

    announce = (
        guild.get_channel(config["announce_channel_id"])
        if config["announce_channel_id"]
        else None
    )

    embed.add_field(
        name="XP SYSTEM",
        value=(
            f"Mode: **{'Normal XP System' if config['enabled'] else 'Disabled'}**\n"
            f"XP per message: **{config['xp_min']}–{config['xp_max']}**\n"
            f"Cooldown: **{config['cooldown']} seconds**\n"
            f"Excluded channels: **{excluded_count}**\n"
            f"Announcement channel: "
            f"**{announce.mention if announce else 'Current message channel / not set'}**"
        ),
        inline=False,
    )

    embed.add_field(
        name="ROLE COLLECTIONS",
        value="\n".join(descriptions),
        inline=False,
    )

    settings = get_live_leaderboard(guild.id)

    live_channel = (
        guild.get_channel(int(settings["channel_id"]))
        if settings
        else None
    )

    embed.add_field(
        name="LEADERBOARD",
        value=(
            f"Live channel: **{live_channel.mention if live_channel else 'Not configured'}**\n"
            f"Personal rank: **{'Enabled' if config['show_personal_rank'] else 'Disabled'}**\n"
            f"Leaderboard display: **Top {LEADERBOARD_LIMIT}**\n"
            "Live board is shared; members use `/lb` for their own rank."
        ),
        inline=False,
    )

    embed.add_field(
        name="ADMIN TOOLS",
        value=(
            "Generate • Delete collection • Delete individual role\n"
            "Reorder roles • Configure XP • Leaderboard settings"
        ),
        inline=False,
    )

    return embed


# =========================================================
# LEVELING COG
# =========================================================

class Leveling(commands.Cog):
    leaderboard_level = app_commands.Group(
        name="leaderboard_level",
        description="Configure the live server leaderboard.",
    )

    leaderboard_level_set = app_commands.Group(
        name="set",
        description="Set leaderboard options.",
        parent=leaderboard_level,
    )

    def __init__(self, bot):
        self.bot = bot
        self.cooldowns = {}
        self.leaderboard_update_tasks = {}
        self.leaderboard_update_locks = {}

        initialize_database()

        self.cooldown_cleanup.start()

    def cog_unload(self):
        self.cooldown_cleanup.cancel()

    # self.cooldowns is keyed per (guild, member) and a key was never removed
    # once created, so a long-running bot slowly built up one entry for every
    # member who had ever sent a message, including people long gone from
    # the server. This just evicts entries idle well past any realistic XP
    # cooldown setting; it never touches anyone who's recently talked, so XP
    # cooldown behavior is unaffected.
    @tasks.loop(hours=1)
    async def cooldown_cleanup(self):
        now = datetime.now(timezone.utc).timestamp()

        for key, ts in list(self.cooldowns.items()):
            if now - ts > 3600:
                self.cooldowns.pop(key, None)

    @cooldown_cleanup.before_loop
    async def before_cooldown_cleanup(self):
        await self.bot.wait_until_ready()

    def member_embed(self, member, data):
        level, current, needed = calculate_level(data["xp"])

        percent = (
            min(100, int(current / needed * 100))
            if needed
            else 100
        )

        embed = make_embed(
            f"{member.display_name} • LEVEL PROFILE",
            color=discord.Color.blurple(),
        )

        embed.set_thumbnail(
            url=member.display_avatar.url
        )

        embed.add_field(
            name="LEVEL",
            value=f"**{level}**",
            inline=True,
        )

        embed.add_field(
            name="TOTAL XP",
            value=f"**{data['xp']:,}**",
            inline=True,
        )

        embed.add_field(
            name="PROGRESS",
            value=f"**{percent}%**",
            inline=True,
        )

        embed.add_field(
            name="NEXT LEVEL",
            value=(
                f"`{progress_bar(current, needed)}`\n"
                f"{current:,} / {needed:,} XP"
            ),
            inline=False,
        )

        return embed

    # -----------------------------------------------------
    # TRUE MEMBER RANK
    # -----------------------------------------------------

    def get_member_rank(self, guild_id, user_id):
        """
        Returns the actual server rank across ALL XP records.

        Ordering:
        1. Highest XP first.
        2. User ID ascending as a consistent tie-breaker.

        Members with 0 XP are not considered ranked.
        """

        with connect_db() as db:
            member = db.execute("""
                SELECT xp, level
                FROM levels
                WHERE guild_id=? AND user_id=?
            """, (
                guild_id,
                user_id,
            )).fetchone()

            if member is None or int(member["xp"]) <= 0:
                return None

            xp = int(member["xp"])

            # NOTE: aliased `player_rank` because RANK is also an SQLite
            # window-function name; avoiding it keeps the query unambiguous.
            rank_row = db.execute("""
                SELECT COUNT(*) + 1 AS player_rank
                FROM levels
                WHERE guild_id=?
                AND xp > 0
                AND (
                    xp > ?
                    OR (xp = ? AND user_id < ?)
                )
            """, (
                guild_id,
                xp,
                xp,
                user_id,
            )).fetchone()

            total_row = db.execute("""
                SELECT COUNT(*) AS total
                FROM levels
                WHERE guild_id=? AND xp > 0
            """, (guild_id,)).fetchone()

        return {
            "rank": int(rank_row["player_rank"]),
            "total": int(total_row["total"]),
            "xp": xp,
            "level": int(member["level"]),
        }

    # -----------------------------------------------------
    # LEADERBOARD EMBED
    # -----------------------------------------------------

    def leaderboard_embed(self, guild, viewer=None):
        with connect_db() as db:
            rows = db.execute("""
                SELECT user_id, xp, level
                FROM levels
                WHERE guild_id=? AND xp > 0
                ORDER BY xp DESC, user_id ASC
                LIMIT ?
            """, (
                guild.id,
                LEADERBOARD_LIMIT,
            )).fetchall()

        embed = make_embed(
            "🏆 SERVER LEADERBOARD",
            color=discord.Color.gold(),
        )

        if not rows:
            embed.description = "No XP records yet."
        else:
            lines = []

            medals = {
                1: "🥇",
                2: "🥈",
                3: "🥉",
            }

            for index, row in enumerate(rows, start=1):
                member = guild.get_member(int(row["user_id"]))

                name = (
                    member.display_name
                    if member
                    else f"Unknown ({row['user_id']})"
                )

                medal = medals.get(index, f"**#{index}**")

                lines.append(
                    f"{medal} **{name}**\n"
                    f"Level **{row['level']}** • "
                    f"{row['xp']:,} XP"
                )

            embed.description = "\n\n".join(lines)

        # Personal rank only makes sense when a real viewer opened the board.
        # With no viewer this is the shared live board: it stays identical for
        # everyone and just points members at /lb.
        config = get_config(guild.id)

        if viewer is None and config["show_personal_rank"]:
            embed.add_field(
                name="🙋 YOUR RANK",
                value="Use `/lb` to see your individual server rank.",
                inline=False,
            )

        if viewer is not None:
            if config["show_personal_rank"]:
                personal = self.get_member_rank(
                    guild.id,
                    viewer.id,
                )

                if personal is None:
                    rank_text = (
                        "You haven't earned XP yet.\n"
                        "Send messages in an XP-enabled channel to get ranked."
                    )
                else:
                    rank_text = (
                        f"**#{personal['rank']} of {personal['total']}**\n"
                        f"Level **{personal['level']}** • "
                        f"{personal['xp']:,} XP"
                    )

                embed.add_field(
                    name=f"🙋 {viewer.display_name} • YOUR RANK",
                    value=rank_text,
                    inline=False,
                )

        embed.set_footer(
            text=(
                "VEXOR • LIVE LEADERBOARD • /lb for your personal rank"
                if viewer is None
                else "VEXOR • LEADERBOARD"
            )
        )

        return embed

    # -----------------------------------------------------
    # LIVE LEADERBOARD
    # -----------------------------------------------------

    async def refresh_live_leaderboard(self, guild):
        """
        Edit (or post) the shared live leaderboard message.
        Returns True when the board was updated/posted, False otherwise.
        """

        settings = get_live_leaderboard(guild.id)

        if not settings:
            return False

        channel = guild.get_channel(
            int(settings["channel_id"])
        )

        if not isinstance(channel, discord.TextChannel):
            return False

        lock = self.leaderboard_update_locks.setdefault(
            guild.id,
            asyncio.Lock(),
        )

        async with lock:
            settings = get_live_leaderboard(guild.id)

            if not settings:
                return False

            message = None
            message_id = settings["message_id"]

            if message_id:
                try:
                    message = await channel.fetch_message(
                        int(message_id)
                    )

                except (
                    discord.NotFound,
                    discord.Forbidden,
                    discord.HTTPException,
                ):
                    message = None

            embed = self.leaderboard_embed(guild)

            if message:
                try:
                    await message.edit(embed=embed)
                    return True

                except discord.HTTPException:
                    log.exception(
                        "Live leaderboard edit failed in guild %s.",
                        guild.id,
                    )

            try:
                message = await channel.send(
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions.none(),
                )

                update_live_leaderboard_message_id(
                    guild.id,
                    message.id,
                )

                return True

            except discord.HTTPException:
                log.exception(
                    "Live leaderboard post failed in guild %s.",
                    guild.id,
                )

                return False

    async def _delete_live_message(self, guild, channel_id, message_id):
        """Best-effort removal of an old live leaderboard message."""

        channel = guild.get_channel(int(channel_id))

        if not isinstance(channel, discord.TextChannel):
            return

        try:
            await channel.get_partial_message(int(message_id)).delete()

        except (
            discord.NotFound,
            discord.Forbidden,
            discord.HTTPException,
        ):
            pass

    async def configure_live_leaderboard(self, guild, channel):
        """
        Set or change the live leaderboard channel.

        `channel` must already be a real discord.TextChannel (see
        resolve_guild_text_channel). Shared by the Admin XP Hub, the
        /leaderboard_level slash command and the prefix command so all three
        behave identically.

        Returns (success, message).
        """

        missing = missing_live_leaderboard_permissions(
            channel,
            guild.me,
        )

        if missing:
            return False, (
                f"I need {', '.join(f'**{name}**' for name in missing)} "
                f"in {channel.mention} to run the live leaderboard."
            )

        previous = get_live_leaderboard(guild.id)
        keep_message_id = None

        if previous:
            previous_channel_id = int(previous["channel_id"])
            previous_message_id = previous["message_id"]

            if previous_channel_id == channel.id:
                # Same channel: keep editing the existing message.
                keep_message_id = previous_message_id

            elif previous_message_id:
                # Channel changed: don't leave an orphaned board behind.
                await self._delete_live_message(
                    guild,
                    previous_channel_id,
                    previous_message_id,
                )

        set_live_leaderboard(
            guild.id,
            channel.id,
            keep_message_id,
        )

        await self.refresh_live_leaderboard(guild)

        settings = get_live_leaderboard(guild.id)

        if settings and settings["message_id"]:
            return True, (
                f"Live leaderboard enabled in {channel.mention}. "
                "It edits the same message automatically as members earn XP."
            )

        return False, (
            f"Channel saved as {channel.mention}, but I couldn't post there. "
            "Check my channel permissions."
        )

    async def disable_live_leaderboard(self, guild):
        """
        Remove the live leaderboard message and its saved configuration.
        Returns True if a live leaderboard had been configured.
        """

        settings = get_live_leaderboard(guild.id)

        if not settings:
            return False

        if settings["message_id"]:
            await self._delete_live_message(
                guild,
                settings["channel_id"],
                settings["message_id"],
            )

        clear_live_leaderboard(guild.id)

        return True

    async def _delayed_leaderboard_refresh(self, guild):
        try:
            await asyncio.sleep(4)

            await self.refresh_live_leaderboard(guild)

        except asyncio.CancelledError:
            raise

        finally:
            self.leaderboard_update_tasks.pop(
                guild.id,
                None,
            )

    def schedule_live_leaderboard_update(self, guild):
        task = self.leaderboard_update_tasks.get(guild.id)

        if task and not task.done():
            return

        self.leaderboard_update_tasks[guild.id] = asyncio.create_task(
            self._delayed_leaderboard_refresh(guild)
        )

    async def cog_unload(self):
        for task in self.leaderboard_update_tasks.values():
            task.cancel()

    # -----------------------------------------------------
    # EXISTING LIVE LEADERBOARD SLASH COMMANDS
    # Kept for compatibility.
    # Admins can also manage everything through the hub.
    # -----------------------------------------------------

    @leaderboard_level_set.command(
        name="channel",
        description="Set the channel for the automatically updating leaderboard.",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def leaderboard_level_set_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ):
        if not interaction.guild:
            return await interaction.response.send_message(
                "Use this command inside a server.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True)

        # `channel` is a real TextChannel here (slash-command transformer),
        # but go through the same resolver as the hub for identical checks.
        resolved, error = await resolve_guild_text_channel(
            interaction.guild,
            channel,
        )

        if error:
            return await interaction.followup.send(
                error,
                ephemeral=True,
            )

        success, message = await self.configure_live_leaderboard(
            interaction.guild,
            resolved,
        )

        await interaction.followup.send(
            message,
            ephemeral=True,
        )

    @leaderboard_level.command(
        name="disable",
        description="Disable and remove this server's live leaderboard.",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def leaderboard_level_disable(
        self,
        interaction: discord.Interaction,
    ):
        if not interaction.guild:
            return await interaction.response.send_message(
                "Use this command inside a server.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True)

        had_settings = await self.disable_live_leaderboard(
            interaction.guild
        )

        await interaction.followup.send(
            (
                "Live leaderboard disabled."
                if had_settings
                else "No live leaderboard was configured."
            ),
            ephemeral=True,
        )

    # -----------------------------------------------------
    # /lb
    # -----------------------------------------------------

    @app_commands.command(
        name="lb",
        description="Show the top 6 server members and your actual rank.",
    )
    async def leaderboard_slash_shortcut(
        self,
        interaction: discord.Interaction,
    ):
        if not interaction.guild:
            return await interaction.response.send_message(
                "Use this command inside a server.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            embed=self.leaderboard_embed(
                interaction.guild,
                viewer=interaction.user,
            )
        )

    # -----------------------------------------------------
    # XP MESSAGE LISTENER
    # -----------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or not message.guild:
            return

        config = get_config(message.guild.id)

        if not config["enabled"]:
            return

        if config["xp_min"] > config["xp_max"]:
            return

        with connect_db() as db:
            excluded = db.execute("""
                SELECT 1
                FROM level_channels
                WHERE guild_id=? AND channel_id=?
            """, (
                message.guild.id,
                message.channel.id,
            )).fetchone()

        if excluded:
            return

        key = (
            message.guild.id,
            message.author.id,
        )

        now = datetime.now(timezone.utc).timestamp()

        if now - self.cooldowns.get(key, 0) < config["cooldown"]:
            return

        self.cooldowns[key] = now

        data = get_user(
            message.guild.id,
            message.author.id,
        )

        gained = random.randint(
            config["xp_min"],
            config["xp_max"],
        )

        old_level = int(data["level"])
        new_xp = int(data["xp"]) + gained

        new_level, _, _ = calculate_level(new_xp)

        save_user(
            message.guild.id,
            message.author.id,
            new_xp,
            new_level,
        )

        self.schedule_live_leaderboard_update(
            message.guild
        )

        if new_level > old_level:
            await sync_member_rewards(
                message.author,
                new_level,
            )

            channel_id = config["announce_channel_id"]

            channel = (
                message.guild.get_channel(channel_id)
                if channel_id
                else message.channel
            )

            # A saved announcement channel may have been deleted (None) or be
            # a non-text channel that can't receive messages.
            if channel is None:
                channel = message.channel

            if isinstance(channel, discord.abc.Messageable):
                embed = make_embed(
                    "✨ LEVEL UP!",
                    f"{message.author.mention} reached **LEVEL {new_level}**!",
                    discord.Color.gold(),
                )

                embed.set_thumbnail(
                    url=message.author.display_avatar.url
                )

                try:
                    await channel.send(embed=embed)

                except discord.HTTPException:
                    # Often a transient edge-level block (e.g. a shared-IP
                    # Cloudflare 429) rather than a real, lasting failure.
                    # Unlike an interaction response, a plain channel.send()
                    # isn't bound to a short response window, so one short
                    # wait-and-retry can recover from a block that has
                    # already cleared by the time we try again.
                    log.warning(
                        "Level-up announcement failed; retrying once "
                        "after a short delay.",
                        exc_info=True
                    )

                    await asyncio.sleep(5)

                    try:
                        await channel.send(embed=embed)

                    except discord.HTTPException:
                        log.exception(
                            "Level-up announcement failed on retry."
                        )

    # -----------------------------------------------------
    # MEMBER DASHBOARD
    # -----------------------------------------------------

    @app_commands.command(
        name="xp_system_hub",
        description="Open the XP and leveling dashboard.",
    )
    async def xp_system_hub(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message(
                "Use this command in a server.",
                ephemeral=True,
            )

        data = get_user(
            interaction.guild.id,
            interaction.user.id,
        )

        await interaction.response.send_message(
            embed=self.member_embed(
                interaction.user,
                data,
            ),
            view=MemberDashboard(self),
            ephemeral=True,
        )

    @app_commands.command(
        name="levels",
        description="Check your level or another member's level.",
    )
    async def levels(
        self,
        interaction: discord.Interaction,
        member: discord.Member = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message(
                "Use this command in a server.",
                ephemeral=True,
            )

        member = member or interaction.user

        data = get_user(
            interaction.guild.id,
            member.id,
        )

        await interaction.response.send_message(
            embed=self.member_embed(member, data)
        )

    @app_commands.command(
        name="levels_leaderboard",
        description="View the top 6 members and your actual server rank.",
    )
    async def levels_leaderboard(
        self,
        interaction: discord.Interaction,
    ):
        if not interaction.guild:
            return await interaction.response.send_message(
                "Use this command in a server.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            embed=self.leaderboard_embed(
                interaction.guild,
                viewer=interaction.user,
            )
        )

    # -----------------------------------------------------
    # ADMIN HUB
    # -----------------------------------------------------

    @app_commands.command(
        name="admin_xp_system_hub",
        description="Open leveling administration.",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def admin_xp_system_hub(
        self,
        interaction: discord.Interaction,
    ):
        if interaction.guild is None:
            return await interaction.response.send_message(
                "Use this command inside a server.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            embed=admin_hub_embed(interaction.guild),
            view=AdminDashboard(self),
            ephemeral=True,
        )

    # -----------------------------------------------------
    # DIRECT ROLE GENERATION COMMAND
    # -----------------------------------------------------

    @app_commands.command(
        name="generate_level_roles",
        description="Generate one themed role collection.",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.choices(collection=[
        app_commands.Choice(name="Normal", value="normal"),
        app_commands.Choice(name="Christmas", value="christmas"),
        app_commands.Choice(name="Halloween", value="halloween"),
    ])
    async def generate_level_roles_command(
        self,
        interaction: discord.Interaction,
        collection: app_commands.Choice[str],
    ):
        if interaction.guild is None:
            return await interaction.response.send_message(
                "Use this command inside a server.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True)

        success, message = await generate_collection(
            interaction.guild,
            collection.value,
        )

        await interaction.followup.send(
            embed=make_embed(
                "ROLE GENERATOR",
                message,
                discord.Color.green() if success else discord.Color.red(),
            ),
            ephemeral=True,
        )

    @app_commands.command(
        name="fix_level_role_order",
        description="Reorder one themed role collection.",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.choices(collection=[
        app_commands.Choice(name="Normal", value="normal"),
        app_commands.Choice(name="Christmas", value="christmas"),
        app_commands.Choice(name="Halloween", value="halloween"),
    ])
    async def fix_level_role_order(
        self,
        interaction: discord.Interaction,
        collection: app_commands.Choice[str],
    ):
        if interaction.guild is None:
            return await interaction.response.send_message(
                "Use this command inside a server.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True)

        success, message = await reorder_collection_roles(
            interaction.guild,
            collection.value,
        )

        await interaction.followup.send(
            embed=make_embed(
                "ROLE ORGANIZER",
                message,
                discord.Color.green() if success else discord.Color.red(),
            ),
            ephemeral=True,
        )

    # -----------------------------------------------------
    # XP CONFIGURATION COMMAND
    # -----------------------------------------------------

    @app_commands.command(
        name="xp_settings",
        description="Configure XP range, cooldown and announcements.",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def xp_settings(
        self,
        interaction: discord.Interaction,
        enabled: bool = None,
        minimum_xp: app_commands.Range[int, 1, 500] = None,
        maximum_xp: app_commands.Range[int, 1, 500] = None,
        cooldown: app_commands.Range[int, 5, 3600] = None,
        announcement_channel: discord.TextChannel = None,
    ):
        if interaction.guild is None:
            return await interaction.response.send_message(
                "Use this command inside a server.",
                ephemeral=True,
            )

        config = get_config(interaction.guild.id)

        minimum = (
            minimum_xp
            if minimum_xp is not None
            else config["xp_min"]
        )

        maximum = (
            maximum_xp
            if maximum_xp is not None
            else config["xp_max"]
        )

        if minimum > maximum:
            return await interaction.response.send_message(
                "Minimum XP cannot exceed maximum XP.",
                ephemeral=True,
            )

        channel_id = (
            announcement_channel.id
            if announcement_channel is not None
            else config["announce_channel_id"]
        )

        with connect_db() as db:
            db.execute("""
                UPDATE level_config
                SET enabled=?,
                    xp_min=?,
                    xp_max=?,
                    cooldown=?,
                    announce_channel_id=?
                WHERE guild_id=?
            """, (
                int(enabled) if enabled is not None else config["enabled"],
                minimum,
                maximum,
                cooldown if cooldown is not None else config["cooldown"],
                channel_id,
                interaction.guild.id,
            ))

            db.commit()

        await interaction.response.send_message(
            "XP settings updated.",
            ephemeral=True,
        )

    @app_commands.command(
        name="xp_exclude_channel",
        description="Toggle XP exclusion for a channel.",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def xp_exclude_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ):
        if interaction.guild is None:
            return await interaction.response.send_message(
                "Use this command inside a server.",
                ephemeral=True,
            )

        with connect_db() as db:
            existing = db.execute("""
                SELECT 1
                FROM level_channels
                WHERE guild_id=? AND channel_id=?
            """, (
                interaction.guild.id,
                channel.id,
            )).fetchone()

            if existing:
                db.execute("""
                    DELETE FROM level_channels
                    WHERE guild_id=? AND channel_id=?
                """, (
                    interaction.guild.id,
                    channel.id,
                ))

                message = (
                    f"XP is now enabled in {channel.mention}."
                )

            else:
                db.execute("""
                    INSERT OR IGNORE INTO level_channels
                    (guild_id, channel_id)
                    VALUES (?, ?)
                """, (
                    interaction.guild.id,
                    channel.id,
                ))

                message = (
                    f"XP is now disabled in {channel.mention}."
                )

            db.commit()

        await interaction.response.send_message(
            message,
            ephemeral=True,
        )

    # -----------------------------------------------------
    # REGISTER AN EXISTING ROLE
    # -----------------------------------------------------

    @app_commands.command(
        name="set_level_role",
        description="Register an existing role for a collection milestone.",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.choices(collection=[
        app_commands.Choice(name="Normal", value="normal"),
        app_commands.Choice(name="Christmas", value="christmas"),
        app_commands.Choice(name="Halloween", value="halloween"),
    ])
    async def set_level_role(
        self,
        interaction: discord.Interaction,
        collection: app_commands.Choice[str],
        level: app_commands.Range[int, 5, 100],
        role: discord.Role,
    ):
        if interaction.guild is None:
            return await interaction.response.send_message(
                "Use this command inside a server.",
                ephemeral=True,
            )

        if level % 5 != 0:
            return await interaction.response.send_message(
                "Milestones must be multiples of 5.",
                ephemeral=True,
            )

        if role.managed:
            return await interaction.response.send_message(
                "That role is managed by an integration.",
                ephemeral=True,
            )

        if role >= interaction.guild.me.top_role:
            return await interaction.response.send_message(
                "The reward role must be below my highest role.",
                ephemeral=True,
            )

        save_collection_role(
            interaction.guild.id,
            collection.value,
            level,
            role.id,
        )

        await interaction.response.send_message(
            f"{role.mention} registered for "
            f"**{COLLECTIONS[collection.value]['label']} LVL {level}**.",
            ephemeral=True,
        )


# =========================================================
# EXTENSION SETUP
# =========================================================

async def setup(bot):
    try:
        initialize_database()

        await bot.add_cog(
            Leveling(bot)
        )

    except Exception:
        # main.py's loader also logs this, but make the cause impossible to miss:
        # if setup fails, EVERY leveling command disappears.
        log.exception(
            "LEVELING FAILED TO LOAD - all leveling commands are unavailable."
        )
        raise

    log.info(
        "Collection-based leveling system loaded."
    )
