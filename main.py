import os
import json
import asyncio
import datetime
import threading

import discord
from discord import app_commands
from discord.ext import commands
from flask import Flask

# ============================================================
# CONFIG
# ============================================================
TOKEN = os.getenv("DISCORD_TOKEN")  # set this as an environment variable, never hardcode it
HARDBAN_FILE = "hardbans.json"
SOFTBAN_ROLE_NAME = "Softbanned"

EMBED_COLOR_SUCCESS = discord.Color.green()
EMBED_COLOR_WARN = discord.Color.orange()
EMBED_COLOR_DANGER = discord.Color.red()
EMBED_COLOR_SEVERE = discord.Color.dark_red()
EMBED_COLOR_INFO = discord.Color.blurple()

# ============================================================
# KEEP-ALIVE WEB SERVER
# Render's free tier only offers "Web Service" plans, which require
# something listening on an HTTP port. This tiny Flask server exists
# ONLY to satisfy that requirement — it has nothing to do with the bot's
# actual function. Pair it with an external uptime pinger (e.g. UptimeRobot,
# cron-job.org) hitting your Render URL every 5–10 minutes, or Render will
# still spin the service down after ~15 minutes of no HTTP traffic and the
# bot will go offline until the next request wakes it back up.
# ============================================================
app = Flask(__name__)


@app.route("/")
def home():
    return "SFZ bot is alive."


def run_web_server():
    port = int(os.getenv("PORT", 10000))  # Render injects PORT automatically
    app.run(host="0.0.0.0", port=port)


def keep_alive():
    thread = threading.Thread(target=run_web_server)
    thread.daemon = True
    thread.start()


# ============================================================
# PERSISTENCE (hardban records)
# ============================================================
def load_hardbans() -> dict:
    if os.path.exists(HARDBAN_FILE):
        with open(HARDBAN_FILE, "r") as f:
            return json.load(f)
    return {}


def save_hardbans(data: dict) -> None:
    with open(HARDBAN_FILE, "w") as f:
        json.dump(data, f, indent=2)


# ============================================================
# BOT SETUP
# ============================================================
intents = discord.Intents.default()
intents.members = True
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)


def make_embed(title: str, description: str, color: discord.Color, requester: discord.Member = None) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color, timestamp=datetime.datetime.utcnow())
    if requester:
        embed.set_footer(text=f"Action by {requester}", icon_url=requester.display_avatar.url)
    return embed


async def get_or_create_softban_role(guild: discord.Guild) -> discord.Role:
    role = discord.utils.get(guild.roles, name=SOFTBAN_ROLE_NAME)
    if role is None:
        role = await guild.create_role(name=SOFTBAN_ROLE_NAME, reason="Softban role auto-created", color=discord.Color.dark_gray())
        for channel in guild.channels:
            try:
                overwrite = channel.overwrites_for(role)
                overwrite.send_messages = False
                overwrite.add_reactions = False
                overwrite.speak = False
                overwrite.stream = False
                overwrite.create_public_threads = False
                overwrite.create_private_threads = False
                await channel.set_permissions(role, overwrite=overwrite, reason="Softban role setup")
            except discord.Forbidden:
                pass
    return role


@bot.event
async def on_ready():
    await bot.tree.sync()
    print(f"Logged in as {bot.user} ({bot.user.id})")


# ============================================================
# ERROR HANDLER (clean embed instead of raw traceback for perms)
# ============================================================
@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        embed = make_embed("🚫 Missing Permissions", "You don't have permission to use this command.", EMBED_COLOR_DANGER)
        await interaction.response.send_message(embed=embed, ephemeral=True)
    elif isinstance(error, app_commands.CheckFailure):
        embed = make_embed("🚫 Access Denied", "This command is restricted.", EMBED_COLOR_DANGER)
        await interaction.response.send_message(embed=embed, ephemeral=True)
    elif isinstance(error, app_commands.TransformerError):
        embed = make_embed(
            "❓ Member Not Found",
            "Couldn't find that member. Start typing their name and **select them from the "
            "dropdown list** that appears above the keyboard — don't type the full name/tag and submit it directly.",
            EMBED_COLOR_WARN
        )
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
    else:
        embed = make_embed("⚠️ Error", f"Something went wrong: `{error}`", EMBED_COLOR_WARN)
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
        raise error


def is_administrator():
    async def predicate(interaction: discord.Interaction) -> bool:
        return interaction.user.guild_permissions.administrator
    return app_commands.check(predicate)


# ============================================================
# /ban  — requires Ban Members
# ============================================================
@bot.tree.command(name="ban", description="Permanently bans a member")
@app_commands.describe(member="The member to ban", reason="Reason for the ban")
@app_commands.checks.has_permissions(ban_members=True)
async def ban(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    await member.ban(reason=f"{reason} | By {interaction.user}")
    embed = make_embed("🔨 Member Banned", f"{member.mention} has been permanently banned.\n**Reason:** {reason}",
                        EMBED_COLOR_DANGER, interaction.user)
    await interaction.response.send_message(embed=embed)


# ============================================================
# /hardban — Administrator ONLY
# ============================================================
@bot.tree.command(name="hardban", description="[Admin only] Bans a member — only you or another Admin can unban them")
@app_commands.describe(member="The member to hardban", reason="Reason for the hardban")
@is_administrator()
async def hardban(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    await member.ban(reason=f"HARDBAN: {reason} | Issued by {interaction.user}")

    data = load_hardbans()
    data[str(member.id)] = {
        "banned_by_id": interaction.user.id,
        "banned_by_name": str(interaction.user),
        "reason": reason,
    }
    save_hardbans(data)

    embed = make_embed(
        "⛔ Hardban Issued",
        f"{member.mention} has been hardbanned.\n"
        f"Only **{interaction.user}** or another **Administrator** can unban them.\n"
        f"If anyone else unbans them, they will be re-banned automatically.\n"
        f"**Reason:** {reason}",
        EMBED_COLOR_SEVERE, interaction.user
    )
    await interaction.response.send_message(embed=embed)


# ============================================================
# Hardban enforcement — fires whenever ANYONE is unbanned
# ============================================================
@bot.event
async def on_member_unban(guild: discord.Guild, user: discord.User):
    data = load_hardbans()
    record = data.get(str(user.id))
    if not record:
        return  # not a hardban, ignore

    await asyncio.sleep(1.5)  # give Discord's audit log a moment to populate

    async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.unban):
        if entry.target.id != user.id:
            continue

        moderator = entry.user
        authorized = (
            moderator.id == record["banned_by_id"]
            or moderator.guild_permissions.administrator
        )

        if authorized:
            # legitimate unban — clear the hardban record
            del data[str(user.id)]
            save_hardbans(data)
        else:
            # unauthorized unban — re-ban immediately
            await guild.ban(user, reason=f"Hardban re-enforced — unauthorized unban attempt by {moderator}")
            log_channel = discord.utils.get(guild.text_channels, name="mod-log")
            if log_channel:
                embed = make_embed(
                    "🔁 Hardban Re-Enforced",
                    f"**{moderator}** attempted to unban {user} who was hardbanned by "
                    f"**{record['banned_by_name']}**. They have been automatically re-banned.",
                    EMBED_COLOR_SEVERE
                )
                await log_channel.send(embed=embed)
        break


# ============================================================
# /kick — requires Kick Members
# ============================================================
@bot.tree.command(name="kick", description="Kicks a member")
@app_commands.describe(member="The member to kick", reason="Reason for the kick")
@app_commands.checks.has_permissions(kick_members=True)
async def kick(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    await member.kick(reason=f"{reason} | By {interaction.user}")
    embed = make_embed("👢 Member Kicked", f"{member.mention} has been kicked.\n**Reason:** {reason}",
                        EMBED_COLOR_WARN, interaction.user)
    await interaction.response.send_message(embed=embed)


# ============================================================
# /timeout — requires Moderate Members
# ============================================================
@bot.tree.command(name="timeout", description="Temporarily mutes a member")
@app_commands.describe(member="The member to time out", minutes="Duration in minutes", reason="Reason")
@app_commands.checks.has_permissions(moderate_members=True)
async def timeout(interaction: discord.Interaction, member: discord.Member, minutes: int, reason: str = "No reason provided"):
    duration = datetime.timedelta(minutes=minutes)
    await member.timeout(duration, reason=f"{reason} | By {interaction.user}")
    embed = make_embed("🔇 Member Timed Out", f"{member.mention} has been timed out for **{minutes} minutes**.\n**Reason:** {reason}",
                        EMBED_COLOR_WARN, interaction.user)
    await interaction.response.send_message(embed=embed)


# ============================================================
# /untimeout — requires Moderate Members
# ============================================================
@bot.tree.command(name="untimeout", description="Removes a timeout")
@app_commands.describe(member="The member to remove the timeout from")
@app_commands.checks.has_permissions(moderate_members=True)
async def untimeout(interaction: discord.Interaction, member: discord.Member):
    await member.timeout(None, reason=f"Timeout removed by {interaction.user}")
    embed = make_embed("🔊 Timeout Removed", f"{member.mention}'s timeout has been removed.", EMBED_COLOR_SUCCESS, interaction.user)
    await interaction.response.send_message(embed=embed)


# ============================================================
# /softban — requires Moderate Members (silences member everywhere)
# ============================================================
@bot.tree.command(name="softban", description="Prevents a member from talking in any channel")
@app_commands.describe(member="The member to softban", reason="Reason")
@app_commands.checks.has_permissions(moderate_members=True)
async def softban(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    role = await get_or_create_softban_role(interaction.guild)
    await member.add_roles(role, reason=f"Softban | {reason} | By {interaction.user}")
    embed = make_embed("🤐 Member Softbanned", f"{member.mention} can no longer talk in any channel.\n**Reason:** {reason}",
                        EMBED_COLOR_WARN, interaction.user)
    await interaction.response.send_message(embed=embed)


# ============================================================
# /unsoftban — companion command to reverse a softban
# ============================================================
@bot.tree.command(name="unsoftban", description="Removes a softban from a member")
@app_commands.describe(member="The member to unsoftban")
@app_commands.checks.has_permissions(moderate_members=True)
async def unsoftban(interaction: discord.Interaction, member: discord.Member):
    role = discord.utils.get(interaction.guild.roles, name=SOFTBAN_ROLE_NAME)
    if role and role in member.roles:
        await member.remove_roles(role, reason=f"Softban removed by {interaction.user}")
        embed = make_embed("🔊 Softban Removed", f"{member.mention} can talk again.", EMBED_COLOR_SUCCESS, interaction.user)
    else:
        embed = make_embed("ℹ️ No Softban Found", f"{member.mention} is not currently softbanned.", EMBED_COLOR_INFO)
    await interaction.response.send_message(embed=embed)


# ============================================================
# /avatar — open to everyone
# ============================================================
@bot.tree.command(name="avatar", description="Shows a member's avatar")
@app_commands.describe(member="The member whose avatar to show")
async def avatar(interaction: discord.Interaction, member: discord.Member = None):
    member = member or interaction.user
    embed = make_embed(f"🖼️ {member.display_name}'s Avatar", "", EMBED_COLOR_INFO)
    embed.set_image(url=member.display_avatar.url)
    await interaction.response.send_message(embed=embed)


# ============================================================
# /lock — requires Manage Channels
# ============================================================
@bot.tree.command(name="lock", description="Locks a channel")
@app_commands.checks.has_permissions(manage_channels=True)
async def lock(interaction: discord.Interaction, channel: discord.TextChannel = None):
    channel = channel or interaction.channel
    overwrite = channel.overwrites_for(interaction.guild.default_role)
    overwrite.send_messages = False
    await channel.set_permissions(interaction.guild.default_role, overwrite=overwrite, reason=f"Locked by {interaction.user}")
    embed = make_embed("🔒 Channel Locked", f"{channel.mention} has been locked.", EMBED_COLOR_WARN, interaction.user)
    await interaction.response.send_message(embed=embed)


# ============================================================
# /unlock — requires Manage Channels
# ============================================================
@bot.tree.command(name="unlock", description="Unlocks a channel")
@app_commands.checks.has_permissions(manage_channels=True)
async def unlock(interaction: discord.Interaction, channel: discord.TextChannel = None):
    channel = channel or interaction.channel
    overwrite = channel.overwrites_for(interaction.guild.default_role)
    overwrite.send_messages = None
    await channel.set_permissions(interaction.guild.default_role, overwrite=overwrite, reason=f"Unlocked by {interaction.user}")
    embed = make_embed("🔓 Channel Unlocked", f"{channel.mention} has been unlocked.", EMBED_COLOR_SUCCESS, interaction.user)
    await interaction.response.send_message(embed=embed)


# ============================================================
# /purge — requires Manage Messages
# ============================================================
@bot.tree.command(name="purge", description="Bulk deletes messages")
@app_commands.describe(amount="Number of messages to delete (max 100)")
@app_commands.checks.has_permissions(manage_messages=True)
async def purge(interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100]):
    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=amount)
    embed = make_embed("🧹 Messages Purged", f"Deleted **{len(deleted)}** messages.", EMBED_COLOR_SUCCESS, interaction.user)
    await interaction.followup.send(embed=embed, ephemeral=True)


# ============================================================
# RUN
# ============================================================
if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN environment variable is not set.")
    keep_alive()
    bot.run(TOKEN)
