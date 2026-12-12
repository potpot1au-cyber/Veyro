# commands/quarantine.py

import discord
from discord import app_commands
from discord.ext import commands

import sqlite3
import json
from pathlib import Path
from datetime import datetime, timezone


# ============================================================
# CONFIGURATION
# ============================================================

DB_PATH = Path(__file__).resolve().parent.parent / "vexor_quarantine.db"

ROLE_NAME = "Quarantined"
CATEGORY_NAME = "Vexor Security"

HONEYPOT_NAME = "honeypot"
QUARANTINE_NAME = "quarantine"
REVIEW_NAME = "quarantine-review"

BRAND = "Powered by ez_k2d"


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
            CREATE TABLE IF NOT EXISTS quarantine_config (
                guild_id INTEGER PRIMARY KEY,
                role_id INTEGER,
                category_id INTEGER,
                quarantine_channel_id INTEGER,
                appeal_channel_id INTEGER,
                honeypot_channel_id INTEGER,
                review_channel_id INTEGER
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS quarantined_members (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                saved_roles TEXT NOT NULL,
                quarantined_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS quarantine_appeals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                explanation TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                reviewed_by INTEGER,
                review_message_id INTEGER
            )
        """)

        config_columns = {
            row["name"]
            for row in db.execute(
                "PRAGMA table_info(quarantine_config)"
            ).fetchall()
        }

        for column in (
            "role_id",
            "category_id",
            "quarantine_channel_id",
            "appeal_channel_id",
            "honeypot_channel_id",
            "review_channel_id"
        ):
            if column not in config_columns:
                db.execute(
                    f"ALTER TABLE quarantine_config ADD COLUMN {column} INTEGER"
                )

        appeal_columns = {
            row["name"]
            for row in db.execute(
                "PRAGMA table_info(quarantine_appeals)"
            ).fetchall()
        }

        for column in ("reviewed_by", "review_message_id"):
            if column not in appeal_columns:
                db.execute(
                    f"ALTER TABLE quarantine_appeals ADD COLUMN {column} INTEGER"
                )


def get_config(guild_id):
    with db_connect() as db:
        return db.execute(
            "SELECT * FROM quarantine_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()


def save_config(guild_id, **values):
    current = get_config(guild_id)

    fields = (
        "role_id",
        "category_id",
        "quarantine_channel_id",
        "appeal_channel_id",
        "honeypot_channel_id",
        "review_channel_id"
    )

    data = {
        field: values.get(
            field,
            current[field] if current else None
        )
        for field in fields
    }

    with db_connect() as db:
        db.execute("""
            INSERT OR REPLACE INTO quarantine_config (
                guild_id,
                role_id,
                category_id,
                quarantine_channel_id,
                appeal_channel_id,
                honeypot_channel_id,
                review_channel_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            guild_id,
            data["role_id"],
            data["category_id"],
            data["quarantine_channel_id"],
            data["appeal_channel_id"],
            data["honeypot_channel_id"],
            data["review_channel_id"]
        ))


def get_quarantined_count(guild_id):
    with db_connect() as db:
        row = db.execute("""
            SELECT COUNT(*) AS total
            FROM quarantined_members
            WHERE guild_id = ?
        """, (guild_id,)).fetchone()

    return row["total"]


def get_quarantine_record(guild_id, user_id):
    with db_connect() as db:
        return db.execute("""
            SELECT * FROM quarantined_members
            WHERE guild_id = ? AND user_id = ?
        """, (guild_id, user_id)).fetchone()


def save_quarantine_record(guild_id, user_id, roles):
    with db_connect() as db:
        db.execute("""
            INSERT OR REPLACE INTO quarantined_members
            (guild_id, user_id, saved_roles, quarantined_at)
            VALUES (?, ?, ?, ?)
        """, (
            guild_id,
            user_id,
            json.dumps(roles),
            datetime.now(timezone.utc).isoformat()
        ))


def delete_quarantine_record(guild_id, user_id):
    with db_connect() as db:
        db.execute("""
            DELETE FROM quarantined_members
            WHERE guild_id = ? AND user_id = ?
        """, (guild_id, user_id))


def create_appeal(guild_id, user_id, explanation):
    with db_connect() as db:
        existing = db.execute("""
            SELECT id FROM quarantine_appeals
            WHERE guild_id = ?
              AND user_id = ?
              AND status IN ('pending', 'processing')
            ORDER BY id DESC
            LIMIT 1
        """, (guild_id, user_id)).fetchone()

        if existing:
            return existing["id"], False

        cursor = db.execute("""
            INSERT INTO quarantine_appeals (
                guild_id,
                user_id,
                explanation,
                status,
                created_at
            )
            VALUES (?, ?, ?, 'pending', ?)
        """, (
            guild_id,
            user_id,
            explanation,
            datetime.now(timezone.utc).isoformat()
        ))

        return cursor.lastrowid, True


def get_appeal(appeal_id):
    with db_connect() as db:
        return db.execute("""
            SELECT * FROM quarantine_appeals
            WHERE id = ?
        """, (appeal_id,)).fetchone()


def get_pending_appeals(guild_id):
    with db_connect() as db:
        return db.execute("""
            SELECT * FROM quarantine_appeals
            WHERE guild_id = ?
              AND status = 'pending'
            ORDER BY id ASC
        """, (guild_id,)).fetchall()


def claim_appeal(appeal_id, reviewer_id):
    with db_connect() as db:
        cursor = db.execute("""
            UPDATE quarantine_appeals
            SET status = 'processing',
                reviewed_by = ?
            WHERE id = ?
              AND status = 'pending'
        """, (reviewer_id, appeal_id))

        return cursor.rowcount == 1


def finish_appeal(appeal_id, status, reviewer_id):
    with db_connect() as db:
        db.execute("""
            UPDATE quarantine_appeals
            SET status = ?,
                reviewed_by = ?
            WHERE id = ?
        """, (status, reviewer_id, appeal_id))


def save_review_message(appeal_id, message_id):
    with db_connect() as db:
        db.execute("""
            UPDATE quarantine_appeals
            SET review_message_id = ?
            WHERE id = ?
        """, (message_id, appeal_id))


# ============================================================
# PERMISSIONS
# ============================================================

def is_staff(member):
    permissions = member.guild_permissions

    return (
        permissions.administrator
        or permissions.manage_guild
        or permissions.manage_roles
    )


def staff_overwrites(guild):
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=False
        )
    }

    for role in guild.roles:
        if role.is_default():
            continue

        permissions = role.permissions

        if (
            permissions.administrator
            or permissions.manage_guild
            or permissions.manage_roles
        ):
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                embed_links=True
            )

    # Make sure Vexor itself can access its private channels.
    if guild.me:
        overwrites[guild.me.top_role] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            embed_links=True,
            manage_messages=True
        )

    return overwrites


def private_quarantine_overwrites(guild, quarantine_role):
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=False
        )
    }

    # Explicitly deny every ordinary role. This prevents a normal
    # member's other role from accidentally granting channel access.
    for role in guild.roles:
        if role.is_default():
            continue

        if role.id == quarantine_role.id:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                embed_links=True
            )
            continue

        permissions = role.permissions

        if (
            permissions.administrator
            or permissions.manage_guild
            or permissions.manage_roles
        ):
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                embed_links=True
            )
        else:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=False
            )

    if guild.me:
        overwrites[guild.me.top_role] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            embed_links=True,
            manage_messages=True
        )

    return overwrites


async def set_quarantine_permission(channel, role, allowed=False):
    overwrite = channel.overwrites_for(role)

    overwrite.view_channel = allowed
    overwrite.send_messages = allowed
    overwrite.send_messages_in_threads = allowed
    overwrite.read_message_history = allowed
    overwrite.connect = allowed

    await channel.set_permissions(
        role,
        overwrite=overwrite,
        reason="Vexor quarantine permissions"
    )


# ============================================================
# CHANNEL HELPERS
# ============================================================

async def get_or_create_role(guild):
    role = discord.utils.get(
        guild.roles,
        name=ROLE_NAME
    )

    if role:
        return role

    return await guild.create_role(
        name=ROLE_NAME,
        reason="Vexor quarantine setup"
    )


async def get_or_create_category(guild):
    category = discord.utils.get(
        guild.categories,
        name=CATEGORY_NAME
    )

    if category:
        return category

    return await guild.create_category(
        CATEGORY_NAME,
        reason="Vexor quarantine setup"
    )


async def get_or_create_text_channel(
    guild,
    name,
    category=None,
    overwrites=None
):
    channel = discord.utils.get(
        guild.text_channels,
        name=name
    )

    if channel:
        if channel.category != category:
            await channel.edit(category=category)

        if overwrites is not None:
            await channel.edit(overwrites=overwrites)

        return channel

    return await guild.create_text_channel(
        name,
        category=category,
        overwrites=overwrites,
        reason="Vexor quarantine setup"
    )


# ============================================================
# EMBEDS
# ============================================================

def honeypot_embed(guild):
    count = get_quarantined_count(guild.id)

    embed = discord.Embed(
        title="⚠️ Restricted Honeypot Zone",
        description=(
            "**DO NOT SEND MESSAGES HERE**\n\n"
            "This channel is a restricted security honeypot.\n\n"
            "Sending a message here triggers Vexor's "
            "automatic security response:\n\n"
            "🗑️ Your triggering message is immediately deleted.\n"
            "🔒 Your server roles are temporarily removed.\n"
            "🛡️ You are assigned the Quarantined role.\n"
            "🚫 Access to regular server channels is restricted.\n\n"
            "**You will NOT be banned or kicked.**\n\n"
            "If you arrived here by mistake, submit an appeal "
            "in the quarantine channel.\n\n"
            f"**Members currently quarantined: {count}**"
        ),
        color=discord.Color.red()
    )

    embed.set_footer(text=BRAND)
    return embed


def appeal_embed(guild, appeal):
    member = guild.get_member(appeal["user_id"])

    username = (
        str(member)
        if member
        else f"Unknown member ({appeal['user_id']})"
    )

    embed = discord.Embed(
        title=f"📨 Quarantine Appeal #{appeal['id']}",
        description=appeal["explanation"][:4000],
        color=discord.Color.orange(),
        timestamp=datetime.fromisoformat(appeal["created_at"])
    )

    embed.add_field(
        name="Applicant",
        value=f"{username}\n`{appeal['user_id']}`",
        inline=False
    )

    embed.add_field(
        name="Status",
        value=appeal["status"].upper(),
        inline=True
    )

    embed.set_footer(text=BRAND)
    return embed


# ============================================================
# QUARANTINE MEMBER
# ============================================================

async def quarantine_member(member, reason="Honeypot triggered"):
    guild = member.guild
    config = get_config(guild.id)

    if not config:
        return False, "Run `/quarantine setup` first."

    quarantine_role = guild.get_role(config["role_id"])

    if quarantine_role is None:
        return False, "The Quarantined role is missing."

    if member.id == guild.owner_id:
        return False, "The server owner cannot be quarantined."

    if member.bot:
        return False, "Bots cannot be quarantined."

    if member.top_role >= guild.me.top_role:
        return False, "I cannot manage this member's highest role."

    if get_quarantine_record(guild.id, member.id):
        return False, "This member is already quarantined."

    saved_roles = [
        role.id
        for role in member.roles
        if not role.is_default()
        and not role.managed
        and role != quarantine_role
        and role < guild.me.top_role
    ]

    # Save roles before changing the member.
    save_quarantine_record(
        guild.id,
        member.id,
        saved_roles
    )

    try:
        await member.add_roles(
            quarantine_role,
            reason=reason
        )

        roles_to_remove = [
            role
            for role in member.roles
            if not role.is_default()
            and not role.managed
            and role != quarantine_role
            and role < guild.me.top_role
        ]

        if roles_to_remove:
            await member.remove_roles(
                *roles_to_remove,
                reason=reason
            )

    except discord.HTTPException:
        return False, (
            "Discord rejected a role change. "
            "The saved role record was kept for staff investigation."
        )

    return True, "Member successfully quarantined."


# ============================================================
# RESTORE MEMBER
# ============================================================

async def restore_member(guild, user_id):
    record = get_quarantine_record(guild.id, user_id)

    if not record:
        return False, "No saved quarantine record was found."

    member = guild.get_member(user_id)

    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            return False, "That member is no longer in the server."

    config = get_config(guild.id)

    if not config:
        return False, "Quarantine has not been configured."

    quarantine_role = guild.get_role(config["role_id"])

    saved_role_ids = json.loads(record["saved_roles"])
    roles_to_restore = []

    for role_id in saved_role_ids:
        role = guild.get_role(role_id)

        if role is None or role.is_default() or role.managed:
            continue

        if role >= guild.me.top_role:
            continue

        if role not in member.roles:
            roles_to_restore.append(role)

    # Restore saved roles before removing quarantine.
    if roles_to_restore:
        await member.add_roles(
            *roles_to_restore,
            reason="Vexor approved quarantine appeal"
        )

    if quarantine_role and quarantine_role in member.roles:
        await member.remove_roles(
            quarantine_role,
            reason="Vexor quarantine released"
        )

    delete_quarantine_record(guild.id, user_id)

    return True, "The member's saved roles have been restored."


# ============================================================
# STAFF REVIEW BUTTONS
# ============================================================

class ReviewView(discord.ui.View):
    def __init__(self, cog, appeal_id, disabled=False):
        super().__init__(timeout=None)

        self.cog = cog
        self.appeal_id = appeal_id

        approve = discord.ui.Button(
            label="Approve",
            emoji="✅",
            style=discord.ButtonStyle.success,
            custom_id=f"vexor:approve:{appeal_id}",
            disabled=disabled
        )

        reject = discord.ui.Button(
            label="Reject",
            emoji="❌",
            style=discord.ButtonStyle.danger,
            custom_id=f"vexor:reject:{appeal_id}",
            disabled=disabled
        )

        approve.callback = self.approve_callback
        reject.callback = self.reject_callback

        self.add_item(approve)
        self.add_item(reject)

    async def approve_callback(self, interaction):
        if not interaction.guild or not is_staff(interaction.user):
            await interaction.response.send_message(
                "You are not authorized to review appeals.",
                ephemeral=True
            )
            return

        appeal = get_appeal(self.appeal_id)

        if not appeal or appeal["status"] != "pending":
            await interaction.response.send_message(
                "This application has already been reviewed.",
                ephemeral=True
            )
            return

        if not claim_appeal(self.appeal_id, interaction.user.id):
            await interaction.response.send_message(
                "Another staff member is already reviewing this application.",
                ephemeral=True
            )
            return

        try:
            success, result = await restore_member(
                interaction.guild,
                appeal["user_id"]
            )
        except discord.HTTPException:
            success = False
            result = "Discord rejected a role change. Check my role permissions."

        if not success:
            finish_appeal(
                self.appeal_id,
                "pending",
                interaction.user.id
            )

            await interaction.response.send_message(
                result,
                ephemeral=True
            )
            return

        finish_appeal(
            self.appeal_id,
            "approved",
            interaction.user.id
        )

        updated = get_appeal(self.appeal_id)
        embed = appeal_embed(interaction.guild, updated)
        embed.color = discord.Color.green()

        embed.add_field(
            name="Reviewed by",
            value=interaction.user.mention,
            inline=False
        )

        await interaction.response.edit_message(
            embed=embed,
            view=ReviewView(
                self.cog,
                self.appeal_id,
                disabled=True
            )
        )

        await self.cog.update_honeypot_panel(interaction.guild)

    async def reject_callback(self, interaction):
        if not interaction.guild or not is_staff(interaction.user):
            await interaction.response.send_message(
                "You are not authorized to review appeals.",
                ephemeral=True
            )
            return

        appeal = get_appeal(self.appeal_id)

        if not appeal or appeal["status"] != "pending":
            await interaction.response.send_message(
                "This application has already been reviewed.",
                ephemeral=True
            )
            return

        if not claim_appeal(self.appeal_id, interaction.user.id):
            await interaction.response.send_message(
                "Another staff member is already reviewing this application.",
                ephemeral=True
            )
            return

        finish_appeal(
            self.appeal_id,
            "rejected",
            interaction.user.id
        )

        updated = get_appeal(self.appeal_id)
        embed = appeal_embed(interaction.guild, updated)
        embed.color = discord.Color.red()

        embed.add_field(
            name="Reviewed by",
            value=interaction.user.mention,
            inline=False
        )

        await interaction.response.edit_message(
            embed=embed,
            view=ReviewView(
                self.cog,
                self.appeal_id,
                disabled=True
            )
        )


# ============================================================
# MEMBER APPEAL MODAL + BUTTON
# ============================================================

class AppealModal(discord.ui.Modal, title="Quarantine Appeal"):
    explanation = discord.ui.TextInput(
        label="Why should your quarantine be lifted?",
        placeholder="Explain your situation...",
        style=discord.TextStyle.paragraph,
        min_length=10,
        max_length=1500,
        required=True
    )

    def __init__(self, cog):
        super().__init__(timeout=300)
        self.cog = cog

    async def on_submit(self, interaction):
        if not interaction.guild:
            await interaction.response.send_message(
                "Submit this appeal inside the server.",
                ephemeral=True
            )
            return

        config = get_config(interaction.guild.id)

        if not config:
            await interaction.response.send_message(
                "Quarantine is not configured.",
                ephemeral=True
            )
            return

        role = interaction.guild.get_role(config["role_id"])

        if role is None or role not in interaction.user.roles:
            await interaction.response.send_message(
                "You are not currently quarantined.",
                ephemeral=True
            )
            return

        appeal_id, created = create_appeal(
            interaction.guild.id,
            interaction.user.id,
            str(self.explanation.value)
        )

        if not created:
            await interaction.response.send_message(
                "You already have a pending appeal. Please wait for staff.",
                ephemeral=True
            )
            return

        try:
            forwarded = await self.cog.forward_appeal(
                interaction.guild,
                appeal_id
            )
        except discord.HTTPException:
            forwarded = False

        if not forwarded:
            await interaction.response.send_message(
                "Your appeal was saved, but Vexor couldn't forward it. Please contact staff.",
                ephemeral=True
            )
            return

        await interaction.response.send_message(
            "✅ Your appeal has been sent privately to the staff review channel.",
            ephemeral=True
        )


class AppealView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Submit an Appeal",
        emoji="📝",
        style=discord.ButtonStyle.primary,
        custom_id="vexor_quarantine_appeal"
    )
    async def appeal_button(self, interaction, button):
        if not interaction.guild:
            await interaction.response.send_message(
                "Use this button inside the server.",
                ephemeral=True
            )
            return

        config = get_config(interaction.guild.id)

        if not config:
            await interaction.response.send_message(
                "Quarantine is not configured.",
                ephemeral=True
            )
            return

        role = interaction.guild.get_role(config["role_id"])

        if role is None or role not in interaction.user.roles:
            await interaction.response.send_message(
                "You are not quarantined.",
                ephemeral=True
            )
            return

        await interaction.response.send_modal(
            AppealModal(self.cog)
        )


# ============================================================
# QUARANTINE COG
# ============================================================

class Quarantine(commands.GroupCog, group_name="quarantine"):

    def __init__(self, bot):
        self.bot = bot
        initialize_database()

    async def cog_load(self):
        self.bot.add_view(AppealView(self))

        with db_connect() as db:
            rows = db.execute("""
                SELECT id, review_message_id
                FROM quarantine_appeals
                WHERE status = 'pending'
            """).fetchall()

        for row in rows:
            if row["review_message_id"]:
                self.bot.add_view(
                    ReviewView(self, row["id"]),
                    message_id=row["review_message_id"]
                )

    # --------------------------------------------------------
    # UPDATE HONEYPOT PANEL
    # --------------------------------------------------------

    async def update_honeypot_panel(self, guild):
        config = get_config(guild.id)

        if not config:
            return

        channel = guild.get_channel(
            config["honeypot_channel_id"]
        )

        if channel is None:
            return

        async for message in channel.history(limit=30):
            if (
                message.author == self.bot.user
                and message.embeds
                and message.embeds[0].title == "⚠️ Restricted Honeypot Zone"
            ):
                await message.edit(
                    embed=honeypot_embed(guild)
                )
                return

    # --------------------------------------------------------
    # FORWARD APPEAL TO STAFF REVIEW CHANNEL
    # --------------------------------------------------------

    async def forward_appeal(self, guild, appeal_id):
        config = get_config(guild.id)

        if not config:
            return False

        channel = guild.get_channel(
            config["review_channel_id"]
        )

        if channel is None:
            return False

        appeal = get_appeal(appeal_id)

        if not appeal:
            return False

        message = await channel.send(
            embed=appeal_embed(guild, appeal),
            view=ReviewView(self, appeal_id)
        )

        save_review_message(
            appeal_id,
            message.id
        )

        return True

    # --------------------------------------------------------
    # SETUP
    # --------------------------------------------------------

    @app_commands.command(
        name="setup",
        description="Set up Vexor's quarantine system."
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def setup_system(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        guild = interaction.guild

        try:
            role = await get_or_create_role(guild)
            category = await get_or_create_category(guild)

            if role >= guild.me.top_role:
                await interaction.followup.send(
                    "Move Vexor's bot role above the Quarantined role, then run setup again.",
                    ephemeral=True
                )
                return

            # Only Quarantined members and staff can see this category.
            private_overwrites = private_quarantine_overwrites(
                guild,
                role
            )

            await category.edit(
                overwrites=private_overwrites
            )

            quarantine_channel = await get_or_create_text_channel(
                guild,
                QUARANTINE_NAME,
                category=category,
                overwrites=private_overwrites
            )

            # Staff-only review channel.
            review_channel = await get_or_create_text_channel(
                guild,
                REVIEW_NAME,
                overwrites=staff_overwrites(guild)
            )

            # Public honeypot, hidden from quarantined members.
            honeypot_overwrites = {
                guild.default_role: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True
                ),
                role: discord.PermissionOverwrite(
                    view_channel=False,
                    send_messages=False,
                    read_message_history=False
                )
            }

            if guild.me:
                honeypot_overwrites[guild.me.top_role] = (
                    discord.PermissionOverwrite(
                        view_channel=True,
                        send_messages=True,
                        read_message_history=True,
                        embed_links=True,
                        manage_messages=True
                    )
                )

            honeypot = await get_or_create_text_channel(
                guild,
                HONEYPOT_NAME,
                overwrites=honeypot_overwrites
            )

            # Delete the old unquarantine channel, if it exists.
            old_appeal_channel = None

            previous_config = get_config(guild.id)

            if previous_config and previous_config["appeal_channel_id"]:
                old_appeal_channel = guild.get_channel(
                    previous_config["appeal_channel_id"]
                )

            if old_appeal_channel is None:
                old_appeal_channel = discord.utils.get(
                    guild.text_channels,
                    name="unquarantine"
                )

            if old_appeal_channel:
                await old_appeal_channel.delete(
                    reason="Vexor removed the old unquarantine channel"
                )

            # Hide Quarantined role from all regular channels.
            for channel in guild.channels:
                if channel.id in (
                    quarantine_channel.id,
                    review_channel.id,
                    honeypot.id
                ):
                    continue

                if isinstance(channel, discord.CategoryChannel):
                    overwrite = channel.overwrites_for(role)
                    overwrite.view_channel = False

                    await channel.set_permissions(
                        role,
                        overwrite=overwrite,
                        reason="Vexor quarantine setup"
                    )

                elif isinstance(
                    channel,
                    (
                        discord.TextChannel,
                        discord.VoiceChannel,
                        discord.ForumChannel
                    )
                ):
                    if channel.category_id == category.id:
                        continue

                    await set_quarantine_permission(
                        channel,
                        role,
                        False
                    )

            save_config(
                guild.id,
                role_id=role.id,
                category_id=category.id,
                quarantine_channel_id=quarantine_channel.id,
                appeal_channel_id=None,
                honeypot_channel_id=honeypot.id,
                review_channel_id=review_channel.id
            )

            # Refresh honeypot warning.
            async for message in honeypot.history(limit=30):
                if (
                    message.author == self.bot.user
                    and message.embeds
                    and message.embeds[0].title == "⚠️ Restricted Honeypot Zone"
                ):
                    await message.delete()

            await honeypot.send(
                embed=honeypot_embed(guild)
            )

            # Refresh member appeal panel.
            async for message in quarantine_channel.history(limit=30):
                if (
                    message.author == self.bot.user
                    and message.embeds
                    and message.embeds[0].title == "🛡️ Vexor Quarantine"
                ):
                    await message.delete()

            panel = discord.Embed(
                title="🛡️ Vexor Quarantine",
                description=(
                    "Your account is currently quarantined.\n\n"
                    "If you believe this action was a mistake, "
                    "submit an appeal using the button below.\n\n"
                    "Your application will be sent privately "
                    "to the staff review channel."
                ),
                color=discord.Color.orange()
            )

            panel.set_footer(text=BRAND)

            await quarantine_channel.send(
                embed=panel,
                view=AppealView(self)
            )

            await interaction.followup.send(
                "✅ **Vexor quarantine setup completed.**\n\n"
                f"Quarantined role: {role.mention}\n"
                f"Quarantine channel: {quarantine_channel.mention}\n"
                f"Honeypot: {honeypot.mention}\n"
                f"Staff review: {review_channel.mention}\n\n"
                "`#unquarantine` is no longer used.",
                ephemeral=True
            )

        except discord.Forbidden:
            await interaction.followup.send(
                "I lack permissions. Give Vexor Manage Roles, Manage Channels, Manage Messages, and View Channels.",
                ephemeral=True
            )

        except discord.HTTPException as error:
            await interaction.followup.send(
                f"Discord returned an error during setup: `{error}`",
                ephemeral=True
            )

    # --------------------------------------------------------
    # MANUAL QUARANTINE
    # --------------------------------------------------------

    @app_commands.command(
        name="member",
        description="Manually quarantine a member."
    )
    @app_commands.checks.has_permissions(manage_roles=True)
    async def quarantine_command(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "Manual staff quarantine"
    ):
        await interaction.response.defer(ephemeral=True)

        success, result = await quarantine_member(
            member,
            reason
        )

        await interaction.followup.send(
            result,
            ephemeral=True
        )

        if success:
            config = get_config(interaction.guild.id)

            channel = interaction.guild.get_channel(
                config["quarantine_channel_id"]
            )

            if channel:
                await channel.send(
                    f"{member.mention} has been quarantined. "
                    "You may submit an appeal using the button above."
                )

            await self.update_honeypot_panel(interaction.guild)

    # --------------------------------------------------------
    # RELEASE MEMBER
    # --------------------------------------------------------

    @app_commands.command(
        name="release",
        description="Release a member and restore their saved roles."
    )
    @app_commands.checks.has_permissions(manage_roles=True)
    async def release_command(
        self,
        interaction: discord.Interaction,
        member: discord.Member
    ):
        await interaction.response.defer(ephemeral=True)

        try:
            success, result = await restore_member(
                interaction.guild,
                member.id
            )
        except discord.HTTPException:
            success = False
            result = "Discord rejected a role change. Check my role permissions."

        await interaction.followup.send(
            result,
            ephemeral=True
        )

        if success:
            await self.update_honeypot_panel(interaction.guild)

    # --------------------------------------------------------
    # REVIEW PENDING APPLICATIONS
    # --------------------------------------------------------

    @app_commands.command(
        name="review",
        description="Check pending appeals in the staff review channel."
    )
    @app_commands.checks.has_permissions(manage_roles=True)
    async def review_command(self, interaction: discord.Interaction):
        config = get_config(interaction.guild.id)

        if not config:
            await interaction.response.send_message(
                "Run `/quarantine setup` first.",
                ephemeral=True
            )
            return

        review_channel = interaction.guild.get_channel(
            config["review_channel_id"]
        )

        if review_channel is None:
            await interaction.response.send_message(
                "The staff review channel is missing. Run `/quarantine setup` again.",
                ephemeral=True
            )
            return

        if interaction.channel_id != review_channel.id:
            await interaction.response.send_message(
                f"Use this command inside {review_channel.mention}.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        pending = get_pending_appeals(interaction.guild.id)

        if not pending:
            await interaction.followup.send(
                "There are currently no pending applications.",
                ephemeral=True
            )
            return

        sent = 0

        for appeal in pending:
            if appeal["review_message_id"]:
                try:
                    await review_channel.fetch_message(
                        appeal["review_message_id"]
                    )
                    continue
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    continue

            try:
                message = await review_channel.send(
                    embed=appeal_embed(interaction.guild, appeal),
                    view=ReviewView(self, appeal["id"])
                )

                save_review_message(
                    appeal["id"],
                    message.id
                )

                sent += 1

            except discord.HTTPException:
                continue

        await interaction.followup.send(
            f"Review check complete.\n"
            f"Pending applications: **{len(pending)}**\n"
            f"New review cards posted: **{sent}**",
            ephemeral=True
        )

    # --------------------------------------------------------
    # HONEYPOT DETECTION
    # --------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or not message.guild:
            return

        config = get_config(message.guild.id)

        if not config:
            return

        if message.channel.id != config["honeypot_channel_id"]:
            return

        # Delete the triggering message.
        try:
            await message.delete()
        except discord.HTTPException:
            pass

        # Quarantine only. No ban or kick.
        success, result = await quarantine_member(
            message.author,
            "Vexor honeypot triggered"
        )

        if success:
            quarantine_channel = message.guild.get_channel(
                config["quarantine_channel_id"]
            )

            if quarantine_channel:
                await quarantine_channel.send(
                    f"{message.author.mention}, Vexor has quarantined your account.\n"
                    "**You have NOT been banned or kicked.**\n"
                    "You may submit an appeal using the button above."
                )

            await self.update_honeypot_panel(message.guild)

    # --------------------------------------------------------
    # PROTECT NEW CHANNELS
    # --------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        config = get_config(channel.guild.id)

        if not config:
            return

        role = channel.guild.get_role(config["role_id"])

        if role is None:
            return

        if channel.id in (
            config["quarantine_channel_id"],
            config["honeypot_channel_id"],
            config["review_channel_id"]
        ):
            return

        # Channels in the private category inherit its restrictions.
        if getattr(channel, "category_id", None) == config["category_id"]:
            return

        try:
            await set_quarantine_permission(
                channel,
                role,
                False
            )
        except discord.HTTPException:
            pass


# ============================================================
# EXTENSION SETUP
# ============================================================

async def setup(bot):
    await bot.add_cog(Quarantine(bot))