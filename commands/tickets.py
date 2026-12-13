
import os
import io
import re
import logging
import sqlite3
import discord

from datetime import datetime, timezone
from discord import app_commands
from discord.ext import commands


# ============================================================
# VEXOR PREMIUM TICKET SYSTEM
# File: commands/tickets.py
# ============================================================

logger = logging.getLogger("Vexor.Tickets")

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")

# Optional configuration through Render environment variables. These are now a server-wide
# fallback only - each guild can set its own per-category ping role with /ticketrole, which
# takes priority (see ping_role_for()).
STAFF_ROLE_ID = int(os.getenv("TICKET_STAFF_ROLE_ID", "0"))
TICKET_CATEGORY_ID = int(os.getenv("TICKET_CATEGORY_ID", "0"))

# Per-guild config key (via bot.get_config/set_config) holding the role ID to ping and grant
# channel access to when a ticket of this category is opened. One key per TICKET_TYPES entry.
PING_ROLE_CONFIG_KEY = "ticket_ping_role_{category}"

# Maximum messages included in a transcript.
TRANSCRIPT_LIMIT = 500


# ============================================================
# TICKET CATEGORY CONFIGURATION
# ============================================================

TICKET_TYPES = {
    "giveaway": {
        "label": "Giveaway Claim",
        "emoji": "🎁",
        "description": (
            "Won a giveaway? Submit your winning proof, "
            "verify your entry, and receive prize instructions."
        ),
    },
    "event": {
        "label": "Event Reward",
        "emoji": "🏆",
        "description": (
            "Need help with an event or competition? "
            "Contact the team about participation and rewards."
        ),
    },
    "member_report": {
        "label": "Member Report",
        "emoji": "🚨",
        "description": (
            "Report inappropriate member behavior privately. "
            "Provide relevant evidence for our moderation team."
        ),
    },
    "staff_report": {
        "label": "Staff Report",
        "emoji": "🛡️",
        "description": (
            "Raise a concern involving a staff member. "
            "Your report will be handled by authorized personnel."
        ),
    },
    "general": {
        "label": "General Support",
        "emoji": "💡",
        "description": (
            "Have another question or problem? "
            "Our support team is available to assist you."
        ),
    },
}


# ============================================================
# DATABASE
# ============================================================

def get_db():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS vexor_tickets (
                channel_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                claimed_by INTEGER,
                created_at TEXT NOT NULL
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_vexor_tickets_owner
            ON vexor_tickets (guild_id, owner_id, status)
        """)


def get_ticket(channel_id):
    with get_db() as db:
        return db.execute(
            "SELECT * FROM vexor_tickets WHERE channel_id = ?",
            (channel_id,)
        ).fetchone()


def get_active_ticket(guild_id, owner_id):
    with get_db() as db:
        return db.execute("""
            SELECT * FROM vexor_tickets
            WHERE guild_id = ?
            AND owner_id = ?
            AND status IN ('open', 'closed')
            LIMIT 1
        """, (guild_id, owner_id)).fetchone()


def save_ticket(guild_id, channel_id, owner_id, category):
    with get_db() as db:
        db.execute("""
            INSERT INTO vexor_tickets (
                channel_id,
                guild_id,
                owner_id,
                category,
                status,
                claimed_by,
                created_at
            )
            VALUES (?, ?, ?, ?, 'open', NULL, ?)
        """, (
            channel_id,
            guild_id,
            owner_id,
            category,
            datetime.now(timezone.utc).isoformat()
        ))


def update_ticket(channel_id, status=None, claimed_by=None):
    with get_db() as db:
        if status is not None:
            db.execute("""
                UPDATE vexor_tickets
                SET status = ?
                WHERE channel_id = ?
            """, (status, channel_id))

        if claimed_by is not None:
            db.execute("""
                UPDATE vexor_tickets
                SET claimed_by = ?
                WHERE channel_id = ?
            """, (claimed_by, channel_id))


def remove_ticket(channel_id):
    with get_db() as db:
        db.execute(
            "DELETE FROM vexor_tickets WHERE channel_id = ?",
            (channel_id,)
        )


# ============================================================
# PERMISSIONS
# ============================================================

def is_staff(member, bot=None):
    """True if `member` can manage tickets: a Discord admin/Manage Channels holder, or anyone
    holding one of this guild's configured ticket ping roles (set per-category with
    /ticketrole, falling back to the legacy TICKET_STAFF_ROLE_ID env var - see
    ping_role_for()). `bot` is optional only for backward compatibility with old call sites;
    every call in this file now passes it so per-category roles are actually recognized."""
    if not isinstance(member, discord.Member):
        return False

    if member.guild_permissions.administrator:
        return True

    if member.guild_permissions.manage_channels:
        return True

    member_role_ids = {role.id for role in member.roles}

    if bot is not None:
        for category_key in TICKET_TYPES:
            role = ping_role_for(bot, member.guild, category_key)
            if role and role.id in member_role_ids:
                return True

        return False

    if STAFF_ROLE_ID:
        return STAFF_ROLE_ID in member_role_ids

    return False


def retry_after_of(error):
    """Best-effort 'Retry-After' (seconds) from a discord.HTTPException's underlying HTTP
    response, for logging only - discord.HTTPException itself has no retry_after attribute
    (that only exists on the separate discord.RateLimited, which Discord's docs say is never
    raised for a global rate limit). Returns None if it can't be read."""
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)

    if not headers:
        return None

    try:
        return float(headers.get("Retry-After"))
    except (TypeError, ValueError):
        return None


def ping_role_for(bot, guild, category_key):
    """The role to ping/grant access to for a new ticket of this category, in order:
    1. The guild's own per-category setting from /ticketrole (bot.get_config), if set and the
       role still exists.
    2. The legacy TICKET_STAFF_ROLE_ID environment variable, as a server-wide fallback so
       existing setups keep working unchanged.
    Returns None if nothing is configured or the configured role no longer exists."""
    raw = bot.get_config(
        guild.id,
        PING_ROLE_CONFIG_KEY.format(category=category_key)
    )

    if raw:
        try:
            role = guild.get_role(int(raw))
        except (TypeError, ValueError):
            role = None

        if role:
            return role

    if STAFF_ROLE_ID:
        return guild.get_role(STAFF_ROLE_ID)

    return None


def make_embed(guild, title, description, color=0x5865F2):
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=datetime.now(timezone.utc)
    )

    if guild:
        embed.set_author(
            name=guild.name,
            icon_url=guild.icon.url if guild.icon else None
        )

        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)

        embed.set_footer(text=f"{guild.name} • Vexor Support")

    return embed


# ============================================================
# TRANSCRIPTS
# ============================================================

async def generate_transcript(channel):
    lines = []

    lines.append(f"SERVER: {channel.guild.name}")
    lines.append(f"CHANNEL: #{channel.name}")
    lines.append(f"CHANNEL ID: {channel.id}")
    lines.append("=" * 60)

    messages = []

    async for message in channel.history(
        limit=TRANSCRIPT_LIMIT,
        oldest_first=True
    ):
        messages.append(message)

    for message in messages:
        timestamp = message.created_at.strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )

        content = message.content or "[No text content]"

        lines.append(f"\n[{timestamp}] {message.author}")
        lines.append(content)

        for attachment in message.attachments:
            lines.append(f"Attachment: {attachment.url}")

        for embed in message.embeds:
            lines.append(f"Embed: {embed.title or 'Untitled'}")

    transcript = "\n".join(lines)

    filename = f"ticket-{channel.id}-transcript.txt"

    return discord.File(
        io.BytesIO(transcript.encode("utf-8")),
        filename=filename
    )


# ============================================================
# FIND OR CREATE TICKET CATEGORY
# ============================================================

async def get_ticket_category(guild):
    if TICKET_CATEGORY_ID:
        category = guild.get_channel(TICKET_CATEGORY_ID)

        if isinstance(category, discord.CategoryChannel):
            return category

        raise RuntimeError(
            "Configured TICKET_CATEGORY_ID is not a valid "
            "category in this server."
        )

    category = discord.utils.get(
        guild.categories,
        name="Support Tickets"
    )

    if category:
        return category

    return await guild.create_category(
        name="Support Tickets",
        reason="Vexor ticket system setup"
    )


# ============================================================
# CREATE PRIVATE TICKET
# ============================================================

async def create_ticket(interaction, category_key, details):
    guild = interaction.guild
    user = interaction.user

    if guild is None:
        await interaction.response.send_message(
            "Tickets can only be created inside a server.",
            ephemeral=True
        )
        return

    existing = get_active_ticket(guild.id, user.id)

    if existing:
        existing_channel = guild.get_channel(
            existing["channel_id"]
        )

        if existing_channel:
            await interaction.response.send_message(
                f"You already have a ticket: {existing_channel.mention}",
                ephemeral=True
            )
            return

        # Clean up stale database entries.
        remove_ticket(existing["channel_id"])

    category_data = TICKET_TYPES.get(category_key)

    if not category_data:
        await interaction.response.send_message(
            "Invalid ticket category.",
            ephemeral=True
        )
        return

    try:
        ticket_category = await get_ticket_category(guild)

        bot_member = guild.me

        if bot_member is None:
            bot_member = guild.get_member(
                interaction.client.user.id
            )

        if bot_member is None:
            raise RuntimeError("Could not identify the bot member.")

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=False
            ),

            user: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True
            ),

            bot_member: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_channels=True,
                manage_messages=True,
                attach_files=True
            )
        }

        ping_role = ping_role_for(interaction.client, guild, category_key)

        if ping_role:
            overwrites[ping_role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True,
                attach_files=True
            )

        safe_name = re.sub(
            r"[^a-z0-9-]",
            "",
            user.name.lower().replace(" ", "-")
        )[:20] or "member"

        channel = await guild.create_text_channel(
            name=f"ticket-{safe_name}",
            category=ticket_category,
            overwrites=overwrites,
            topic=(
                f"Vexor ticket | Owner: {user.id} | "
                f"Category: {category_data['label']}"
            ),
            reason=f"Support ticket opened by {user}"
        )

        save_ticket(
            guild.id,
            channel.id,
            user.id,
            category_key
        )

        embed = make_embed(
            guild,
            f"{category_data['emoji']} {category_data['label']}",
            (
                f"Welcome, {user.mention}!\n\n"
                f"{category_data['description']}\n\n"
                f"**Your request:**\n{details}\n\n"
                "A support team member will assist you shortly.\n\n"
                "Please remain patient while your request is reviewed."
            )
        )

        embed.add_field(
            name="Ticket Owner",
            value=user.mention,
            inline=True
        )

        embed.add_field(
            name="Ticket Status",
            value="🟢 Open",
            inline=True
        )

        ping_content = user.mention

        if ping_role:
            ping_content = f"{ping_role.mention} {ping_content}"

        await channel.send(
            content=ping_content,
            embed=embed,
            view=TicketControls(),
            allowed_mentions=discord.AllowedMentions(
                users=True,
                roles=True,
                everyone=False
            )
        )

        await interaction.response.send_message(
            f"Your ticket has been created: {channel.mention}",
            ephemeral=True
        )

    except discord.Forbidden:
        try:
            await interaction.response.send_message(
                "I don't have sufficient Discord permissions to create "
                "your ticket. Please contact a server administrator.",
                ephemeral=True
            )
        except discord.HTTPException:
            logger.warning("Could not notify the user about a Forbidden ticket-creation failure.")

    except discord.HTTPException as error:
        # If `error` is itself a 429, this response call hits the same rate
        # limit that just failed - guard it the same way ticketpanel does,
        # so one failure can't cascade into a second failed Discord request.
        if getattr(error, "status", None) == 429:
            logger.warning(
                "Ticket creation rate-limited in guild %s "
                "(retry_after=%s). Not retrying automatically.",
                guild.id,
                retry_after_of(error)
            )
            message = (
                "⚠️ Discord is rate-limiting this bot right now, so your "
                "ticket could not be created. Please wait a minute and "
                "try again - do not retry repeatedly."
            )
        else:
            message = (
                f"Discord returned an error while creating your ticket: "
                f"{error}"
            )

        try:
            await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            logger.warning("Could not notify the user about a failed ticket creation.")

    except Exception as error:
        try:
            await interaction.response.send_message(
                f"Ticket creation failed: {error}",
                ephemeral=True
            )
        except discord.HTTPException:
            logger.warning("Could not notify the user about an unexpected ticket-creation failure.")


# ============================================================
# TICKET DESCRIPTION MODAL
# ============================================================

class TicketModal(discord.ui.Modal):

    def __init__(self, category_key):
        category = TICKET_TYPES[category_key]

        super().__init__(
            title=f"{category['label']} Request",
            timeout=300
        )

        self.category_key = category_key

        self.details = discord.ui.TextInput(
            label="Explain your request",
            placeholder="Provide the details our support team needs...",
            style=discord.TextStyle.paragraph,
            min_length=10,
            max_length=1500,
            required=True
        )

        self.add_item(self.details)

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)

        await create_ticket(
            interaction,
            self.category_key,
            self.details.value
        )


# ============================================================
# TICKET SELECTION DROPDOWN
# ============================================================

class TicketSelect(discord.ui.Select):

    def __init__(self):
        options = []

        for key, data in TICKET_TYPES.items():
            options.append(
                discord.SelectOption(
                    label=data["label"],
                    value=key,
                    emoji=data["emoji"],
                    description=data["description"][:100]
                )
            )

        super().__init__(
            placeholder="Choose a support department...",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="vexor:ticket:select"
        )

    async def callback(self, interaction):
        category_key = self.values[0]

        if category_key not in TICKET_TYPES:
            await interaction.response.send_message(
                "Invalid ticket category.",
                ephemeral=True
            )
            return

        existing = get_active_ticket(
            interaction.guild_id,
            interaction.user.id
        )

        if existing:
            channel = interaction.guild.get_channel(
                existing["channel_id"]
            )

            if channel:
                await interaction.response.send_message(
                    f"You already have a ticket: {channel.mention}",
                    ephemeral=True
                )
                return

        try:
            await interaction.response.send_modal(
                TicketModal(category_key)
            )

        except discord.HTTPException:
            # Most often Discord's edge temporarily rejecting the request
            # (e.g. a Cloudflare-level 429 unrelated to this bot's own
            # traffic) rather than anything wrong with the ticket itself.
            # Silently dropping it here left the user staring at a dropdown
            # that visibly did nothing, with no indication it failed or
            # that retrying might help.
            logger.exception(
                "Could not open ticket modal for %s in guild %s.",
                interaction.user.id,
                interaction.guild_id
            )

            if not interaction.response.is_done():
                try:
                    await interaction.response.send_message(
                        "Something went wrong opening that ticket form. "
                        "Please try again in a moment.",
                        ephemeral=True
                    )
                except discord.HTTPException:
                    logger.exception(
                        "Could not even send the ticket-modal failure "
                        "message."
                    )


class TicketPanelView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketSelect())


# ============================================================
# TICKET MANAGEMENT BUTTONS
# ============================================================

class TicketControls(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    async def get_current_ticket(self, interaction):
        ticket = get_ticket(interaction.channel_id)

        if ticket is None:
            await interaction.response.send_message(
                "This channel is not registered as a Vexor ticket.",
                ephemeral=True
            )
            return None

        return ticket

    @discord.ui.button(
        label="Claim",
        emoji="🙋",
        style=discord.ButtonStyle.primary,
        custom_id="vexor:ticket:claim"
    )
    async def claim(self, interaction, button):
        ticket = await self.get_current_ticket(interaction)

        if ticket is None:
            return

        if not is_staff(interaction.user, interaction.client):
            await interaction.response.send_message(
                "Only authorized support staff can claim tickets.",
                ephemeral=True
            )
            return

        if ticket["status"] != "open":
            await interaction.response.send_message(
                "This ticket is not currently open.",
                ephemeral=True
            )
            return

        if ticket["claimed_by"]:
            await interaction.response.send_message(
                "This ticket has already been claimed.",
                ephemeral=True
            )
            return

        update_ticket(
            interaction.channel_id,
            claimed_by=interaction.user.id
        )

        await interaction.response.send_message(
            f"🙋 This ticket has been claimed by {interaction.user.mention}."
        )

    @discord.ui.button(
        label="Close",
        emoji="🔒",
        style=discord.ButtonStyle.secondary,
        custom_id="vexor:ticket:close"
    )
    async def close(self, interaction, button):
        ticket = await self.get_current_ticket(interaction)

        if ticket is None:
            return

        owner = ticket["owner_id"]

        if interaction.user.id != owner and not is_staff(interaction.user, interaction.client):
            await interaction.response.send_message(
                "You cannot close someone else's ticket.",
                ephemeral=True
            )
            return

        if ticket["status"] == "closed":
            await interaction.response.send_message(
                "This ticket is already closed.",
                ephemeral=True
            )
            return

        try:
            transcript = await generate_transcript(interaction.channel)

            owner_member = interaction.guild.get_member(owner)

            if owner_member:
                await interaction.channel.set_permissions(
                    owner_member,
                    view_channel=True,
                    send_messages=False,
                    read_message_history=True
                )

            update_ticket(
                interaction.channel_id,
                status="closed"
            )

            await interaction.response.send_message(
                "🔒 Ticket closed. Here is the conversation transcript.",
                file=transcript,
                ephemeral=True
            )

            await interaction.channel.send(
                embed=make_embed(
                    interaction.guild,
                    "🔒 Ticket Closed",
                    (
                        f"Closed by {interaction.user.mention}.\n\n"
                        "Authorized staff can reopen this ticket if needed."
                    ),
                    color=0xE0A03A
                )
            )

        except discord.Forbidden:
            await interaction.response.send_message(
                "I lack permission to close this ticket.",
                ephemeral=True
            )

    @discord.ui.button(
        label="Reopen",
        emoji="🔓",
        style=discord.ButtonStyle.success,
        custom_id="vexor:ticket:reopen"
    )
    async def reopen(self, interaction, button):
        ticket = await self.get_current_ticket(interaction)

        if ticket is None:
            return

        if not is_staff(interaction.user, interaction.client):
            await interaction.response.send_message(
                "Only authorized staff can reopen tickets.",
                ephemeral=True
            )
            return

        if ticket["status"] != "closed":
            await interaction.response.send_message(
                "This ticket is already open.",
                ephemeral=True
            )
            return

        try:
            owner_member = interaction.guild.get_member(
                ticket["owner_id"]
            )

            if owner_member is None:
                await interaction.response.send_message(
                    "The ticket owner is no longer in this server.",
                    ephemeral=True
                )
                return

            await interaction.channel.set_permissions(
                owner_member,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True
            )

            update_ticket(
                interaction.channel_id,
                status="open"
            )

            await interaction.response.send_message(
                f"🔓 Ticket reopened by {interaction.user.mention}."
            )

        except discord.Forbidden:
            await interaction.response.send_message(
                "I lack permission to reopen this ticket.",
                ephemeral=True
            )

    @discord.ui.button(
        label="Delete",
        emoji="🗑️",
        style=discord.ButtonStyle.danger,
        custom_id="vexor:ticket:delete"
    )
    async def delete(self, interaction, button):
        ticket = await self.get_current_ticket(interaction)

        if ticket is None:
            return

        if not is_staff(interaction.user, interaction.client):
            await interaction.response.send_message(
                "Only authorized staff can delete tickets.",
                ephemeral=True
            )
            return

        channel = interaction.channel

        try:
            transcript = await generate_transcript(channel)

            await channel.delete(
                reason=f"Ticket deleted by {interaction.user}"
            )

            remove_ticket(channel.id)

            await interaction.response.send_message(
                "🗑️ Ticket deleted. The transcript is attached.",
                file=transcript,
                ephemeral=True
            )

        except discord.Forbidden:
            await interaction.response.send_message(
                "I lack permission to delete this ticket.",
                ephemeral=True
            )


# ============================================================
# MAIN TICKET COG
# ============================================================

class VexorTickets(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        initialize_database()

    async def cog_load(self):
        # Register persistent views after every restart.
        self.bot.add_view(TicketPanelView())
        self.bot.add_view(TicketControls())

    @app_commands.command(
        name="ticketpanel",
        description="Post the Vexor premium support panel."
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def ticketpanel(self, interaction: discord.Interaction):

        embed = make_embed(
            interaction.guild,
            "🎫 Support Center",
            (
                "Welcome to our official support center.\n\n"
                "Need assistance? Select a department below to "
                "open a private support request.\n\n"
                "### Available Departments\n"
                "🎁 **Giveaway Claim** — Verify your winning entry "
                "and collect your prize.\n\n"
                "🏆 **Event Reward** — Resolve questions about "
                "events, competitions, and rewards.\n\n"
                "🚨 **Member Report** — Privately report community "
                "misconduct and provide evidence.\n\n"
                "🛡️ **Staff Report** — Submit confidential concerns "
                "involving staff members.\n\n"
                "💡 **General Support** — Get help with other "
                "questions or problems.\n\n"
                "### Before Opening a Ticket\n"
                "Please provide accurate information and any relevant "
                "screenshots or evidence.\n\n"
                "### Support Queue\n"
                "Our team will review your request as soon as possible. "
                "Response times depend on staff availability.\n\n"
                "### Privacy\n"
                "Tickets are visible only to their owner and authorized "
                "support personnel."
            )
        )

        embed.add_field(
            name="📌 Important",
            value=(
                "Please do not open multiple tickets for the same issue. "
                "Thank you for respecting our support team."
            ),
            inline=False
        )

        try:
            await interaction.channel.send(
                embed=embed,
                view=TicketPanelView()
            )

        except discord.HTTPException as exc:
            # A failed panel post must not blow up into the global app-command
            # error handler here: that handler's own reply (via respond() in
            # main.py) hits this exact same rate limit if this was a 429,
            # turning one failure into a second failed Discord request right
            # when backing off is what's needed. Report it locally instead,
            # once, with no retry - retrying into an active rate limit is
            # exactly what must not happen.
            if exc.status == 429:
                logger.warning(
                    "Ticket panel post rate-limited in guild %s "
                    "(retry_after=%s). Not retrying automatically.",
                    interaction.guild_id,
                    retry_after_of(exc)
                )
                message = (
                    "⚠️ Discord is rate-limiting this bot right now, so the "
                    "panel could not be posted. Please wait a minute and "
                    "run `/ticketpanel` again - do not retry repeatedly."
                )
            else:
                logger.exception("Could not post the ticket panel.")
                message = (
                    "⚠️ The panel could not be posted due to a Discord API "
                    "error. Please try again shortly."
                )

            try:
                await interaction.response.send_message(message, ephemeral=True)
            except discord.HTTPException:
                # Already rate-limited or otherwise unable to respond - the
                # warning above is already logged, so there's nothing safe
                # left to do but give up on this interaction quietly.
                logger.warning(
                    "Could not notify the user about the ticket panel "
                    "failure; the interaction response itself failed."
                )
            return

        await interaction.response.send_message(
            "✅ Vexor Support Panel has been published.",
            ephemeral=True
        )

    @app_commands.command(
        name="ticketrole",
        description="Choose which role gets pinged and given access when a ticket category is opened."
    )
    @app_commands.describe(
        category="Which ticket department this applies to.",
        role="The role to ping and grant access. Leave empty to stop pinging a role for this category."
    )
    @app_commands.choices(category=[
        app_commands.Choice(name=data["label"], value=key)
        for key, data in TICKET_TYPES.items()
    ])
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def ticketrole(
        self,
        interaction: discord.Interaction,
        category: app_commands.Choice[str],
        role: discord.Role = None
    ):
        config_key = PING_ROLE_CONFIG_KEY.format(category=category.value)

        if role is None:
            self.bot.set_config(interaction.guild_id, config_key, "")

            await interaction.response.send_message(
                f"🔕 **{category.name}** tickets will no longer ping a role "
                f"(falling back to the server default, if any).",
                ephemeral=True
            )
            return

        self.bot.set_config(interaction.guild_id, config_key, role.id)

        await interaction.response.send_message(
            f"🔔 **{category.name}** tickets will now ping {role.mention} "
            f"and grant that role access to the ticket.",
            ephemeral=True
        )


# ============================================================
# EXTENSION SETUP
# ============================================================

async def setup(bot):
    await bot.add_cog(VexorTickets(bot))
