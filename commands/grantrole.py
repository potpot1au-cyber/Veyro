"""
/grantrole

Usage:
    /grantrole user:@user role:@role

Who can use it:
* Bot owner: no role hierarchy limits for themselves.
* Staff (Manage Roles or Administrator): normal hierarchy rules. They can
  only give roles BELOW their own highest role, and only to members below
  their own highest role (the server owner can give any role below the bot).
* Everyone else: denied.

Discord's own limits on the BOT always apply: the bot needs Manage Roles
and its highest role must be above the role being given.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")


class GrantRole(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    # --------------------------------------------------------
    # HELPERS
    # --------------------------------------------------------

    async def reply(self, interaction, title, description, color=None, ephemeral=True):
        embed = discord.Embed(
            title=title,
            description=description,
            color=color or discord.Color.blurple(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_footer(text="Vexor Management System")

        send = (
            interaction.followup.send
            if interaction.response.is_done()
            else interaction.response.send_message
        )

        await send(
            embed=embed,
            ephemeral=ephemeral,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def log_to_security(self, guild, text):
        """Post to the server's security log channel if one is configured in the dashboard."""
        try:
            with sqlite3.connect(DB_PATH) as db:
                row = db.execute(
                    "SELECT value FROM config WHERE guild_id=? AND key='log_security'",
                    (guild.id,),
                ).fetchone()

            channel = guild.get_channel(int(row[0])) if row else None

            if channel:
                embed = discord.Embed(
                    title="Role Granted",
                    description=text,
                    color=discord.Color.orange(),
                    timestamp=datetime.now(timezone.utc),
                )
                embed.set_footer(text="Vexor Management System")
                await channel.send(embed=embed)

        except (sqlite3.Error, discord.HTTPException, ValueError):
            pass

    # --------------------------------------------------------
    # COMMAND
    # --------------------------------------------------------

    @app_commands.command(
        name="grantrole",
        description="Give a member a role, with hierarchy checks."
    )
    @app_commands.describe(
        user="The member to give the role to.",
        role="The role to give.",
    )
    @app_commands.guild_only()
    async def grantrole(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        role: discord.Role,
    ):
        guild = interaction.guild
        author = interaction.user

        is_bot_owner = await self.bot.is_owner(author)

        # Everyone except the bot owner needs Manage Roles (or Administrator).
        if not is_bot_owner:
            perms = author.guild_permissions

            if not (perms.administrator or perms.manage_roles):
                return await self.reply(
                    interaction, "Denied",
                    "You need the **Manage Roles** permission to use this.",
                    discord.Color.red(),
                )

        # Limits that belong to the BOT (Discord enforces these; they can't be bypassed).
        me = guild.me

        if role.is_default():
            return await self.reply(
                interaction, "Denied", "Everyone already has @everyone.",
                discord.Color.red(),
            )

        if role.managed:
            return await self.reply(
                interaction, "Denied",
                "That role is managed by an integration and can't be assigned.",
                discord.Color.red(),
            )

        if not me.guild_permissions.manage_roles:
            return await self.reply(
                interaction, "Missing Permission",
                "I need the **Manage Roles** permission in this server.",
                discord.Color.red(),
            )

        if role >= me.top_role:
            return await self.reply(
                interaction, "Role Too High",
                f"{role.mention} is above my highest role, and Discord doesn't let "
                "me give roles above my own. Move my role higher in "
                "Server Settings → Roles.",
                discord.Color.red(),
            )

        # Normal hierarchy rules for everyone except the bot owner.
        if not is_bot_owner:
            if user.id == author.id:
                return await self.reply(
                    interaction, "Denied", "You can't give roles to yourself.",
                    discord.Color.red(),
                )

            if user.id == guild.owner_id:
                return await self.reply(
                    interaction, "Denied", "You can't change the server owner's roles.",
                    discord.Color.red(),
                )

            if author.id != guild.owner_id:
                if role >= author.top_role:
                    return await self.reply(
                        interaction, "Denied",
                        "That role is above or equal to your highest role.",
                        discord.Color.red(),
                    )

                if user.top_role >= author.top_role:
                    return await self.reply(
                        interaction, "Denied",
                        "That member has an equal or higher role than you.",
                        discord.Color.red(),
                    )

        if role in user.roles:
            return await self.reply(
                interaction, "Already Has Role",
                f"{user.mention} already has {role.mention}.",
            )

        try:
            await user.add_roles(
                role,
                reason=(
                    f"Granted by {'bot owner ' if is_bot_owner else ''}"
                    f"{author} ({author.id})"
                ),
            )

        except discord.Forbidden:
            return await self.reply(
                interaction, "Permission Error",
                "Discord denied that action. Check my role position.",
                discord.Color.red(),
            )

        except discord.HTTPException as exc:
            return await self.reply(
                interaction, "Error", f"Discord returned an error: {exc}",
                discord.Color.red(),
            )

        await self.reply(
            interaction,
            "Role Granted",
            f"{role.mention} was given to {user.mention}.",
            discord.Color.green(),
            ephemeral=False,
        )

        await self.log_to_security(
            guild,
            f"**Member:** {user.mention}\n"
            f"**Role:** {role.mention}\n"
            f"**Granted by{' bot owner' if is_bot_owner else ''}:** {author.mention}",
        )


async def setup(bot):
    await bot.add_cog(GrantRole(bot))