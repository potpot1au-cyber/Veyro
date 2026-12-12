"""
/promote and /demote

Usage:
    /promote user:@user
    /demote user:@user

How the "rank hierarchy" is detected:
    There is no separate config for ranks. The bot builds the rank ladder
    straight from the server's own roles (Discord's native role order),
    the same role system /grantrole and the moderation commands already
    rely on:

        ladder = every role in the guild, EXCLUDING
                 - @everyone
                 - roles managed by an integration/bot
                 - roles at or above the bot's own top role (the bot
                   could never assign/remove these anyway)
        sorted lowest -> highest by Discord role position.

    A member's "current rank" is whichever ladder role they hold that
    sits highest in that order. Promote/demote simply moves them to the
    adjacent rung and swaps the role accordingly.

Who can use it:
* Bot owner: no role hierarchy limits for themselves.
* Staff (Manage Roles or Administrator): normal hierarchy rules, same as
  /grantrole. They can only touch members below their own highest role,
  and can only hand out ranks below their own highest role.
* Everyone else: denied.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")


class Ranks(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    # --------------------------------------------------------
    # HELPERS
    # --------------------------------------------------------

    async def reply(self, interaction, title, description, color=None, ephemeral=False):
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

    async def log_to_security(self, guild, title, text, color):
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
                    title=title,
                    description=text,
                    color=color,
                    timestamp=datetime.now(timezone.utc),
                )
                embed.set_footer(text="Vexor Management System")
                await channel.send(embed=embed)

        except (sqlite3.Error, discord.HTTPException, ValueError):
            pass

    def get_rank_ladder(self, guild: discord.Guild) -> list[discord.Role]:
        """
        The server's rank hierarchy, lowest -> highest, built automatically
        from the guild's own roles (see module docstring).
        """
        me = guild.me

        ladder = [
            role for role in guild.roles
            if not role.is_default()
            and not role.managed
            and me is not None
            and role < me.top_role
        ]

        ladder.sort(key=lambda r: r.position)

        return ladder

    def get_current_rank(self, member: discord.Member, ladder: list[discord.Role]):
        """
        Returns (index, role) for the highest-positioned ladder role the
        member currently holds, or (None, None) if they hold none of them.
        """
        held = [role for role in ladder if role in member.roles]

        if not held:
            return None, None

        held.sort(key=lambda r: r.position)
        top = held[-1]

        return ladder.index(top), top

    def can_manage_ranks(self, author: discord.Member) -> bool:
        perms = author.guild_permissions
        return bool(perms.administrator or perms.manage_roles)

    # --------------------------------------------------------
    # SHARED LOGIC FOR /promote AND /demote
    # --------------------------------------------------------

    async def _run(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        *,
        direction: int,
    ):
        """direction = +1 for promote, -1 for demote."""

        # Defer immediately: the permission checks + two role API calls
        # below can take longer than Discord's 3-second interaction
        # window, and a late response causes a 404 Unknown interaction.
        # Public (not ephemeral) so everyone in the channel sees the
        # result, including denials/errors.
        await interaction.response.defer(ephemeral=False)

        guild = interaction.guild
        author = interaction.user
        me = guild.me

        is_bot_owner = await self.bot.is_owner(author)

        if not is_bot_owner and not self.can_manage_ranks(author):
            return await self.reply(
                interaction, "Denied",
                "You need the **Manage Roles** permission to use this.",
                discord.Color.red(),
            )

        if me is None or not me.guild_permissions.manage_roles:
            return await self.reply(
                interaction, "Missing Permission",
                "I need the **Manage Roles** permission in this server.",
                discord.Color.red(),
            )

        if user.bot:
            return await self.reply(
                interaction, "Denied", "Bots don't have a rank.",
                discord.Color.red(),
            )

        if not is_bot_owner:
            if user.id == author.id:
                return await self.reply(
                    interaction, "Denied", "You can't change your own rank.",
                    discord.Color.red(),
                )

            if user.id == guild.owner_id:
                return await self.reply(
                    interaction, "Denied", "You can't change the server owner's rank.",
                    discord.Color.red(),
                )

            if author.id != guild.owner_id and user.top_role >= author.top_role:
                return await self.reply(
                    interaction, "Denied",
                    "That member has an equal or higher role than you.",
                    discord.Color.red(),
                )

        ladder = self.get_rank_ladder(guild)

        if len(ladder) < 2:
            return await self.reply(
                interaction, "No Rank Hierarchy Found",
                "I couldn't find at least two roles I can manage to form a "
                "rank hierarchy. Make sure my highest role sits above the "
                "ranks you want me to manage, in Server Settings → Roles.",
                discord.Color.red(),
            )

        current_index, current_role = self.get_current_rank(user, ladder)

        if current_role is None:
            return await self.reply(
                interaction, "No Recognized Rank",
                f"{user.mention} doesn't hold any role I recognize as part "
                "of the server's rank hierarchy, so I can't promote or "
                "demote them.",
                discord.Color.red(),
            )

        target_index = current_index + direction

        if target_index < 0:
            return await self.reply(
                interaction, "Already Lowest Rank",
                f"{user.mention} is already at the lowest rank "
                f"(**{current_role.name}**).",
                discord.Color.red(),
            )

        if target_index >= len(ladder):
            return await self.reply(
                interaction, "Already Highest Rank",
                f"{user.mention} is already at the highest rank "
                f"(**{current_role.name}**).",
                discord.Color.red(),
            )

        target_role = ladder[target_index]

        if not is_bot_owner and author.id != guild.owner_id:
            if target_role >= author.top_role:
                return await self.reply(
                    interaction, "Denied",
                    f"{target_role.mention} is above or equal to your "
                    "highest role.",
                    discord.Color.red(),
                )

        # Swap the roles in a single atomic edit: drop exactly the old
        # rank role and add exactly the new one. Doing this as one API
        # call (instead of a separate remove_roles + add_roles) avoids
        # the member ending up with both roles, or neither, if the two
        # calls were ever applied out of order.
        new_roles = [role for role in user.roles if role.id != current_role.id]
        new_roles.append(target_role)

        try:
            await user.edit(
                roles=new_roles,
                reason=(
                    f"Rank change by {'bot owner ' if is_bot_owner else ''}"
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

        if direction > 0:
            emoji, verb, color = "🎉", "promoted", discord.Color.green()
        else:
            emoji, verb, color = "📉", "demoted", discord.Color.orange()

        bang = "!" if direction > 0 else "."

        embed = discord.Embed(
            description=(
                f"{emoji} {user.mention} has been {verb} from "
                f"**{current_role.name}** to **{target_role.name}**{bang}"
            ),
            color=color,
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_author(
            name=str(user),
            icon_url=user.display_avatar.url if user.display_avatar else None,
        )
        embed.add_field(name="Previous Rank", value=current_role.mention, inline=True)
        embed.add_field(name="New Rank", value=target_role.mention, inline=True)
        embed.set_footer(text="Vexor Management System")

        send = (
            interaction.followup.send
            if interaction.response.is_done()
            else interaction.response.send_message
        )

        await send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

        await self.log_to_security(
            guild,
            f"Member {verb.capitalize()}",
            f"**Member:** {user.mention}\n"
            f"**From:** {current_role.mention}\n"
            f"**To:** {target_role.mention}\n"
            f"**By{' bot owner' if is_bot_owner else ''}:** {author.mention}",
            color,
        )

    # --------------------------------------------------------
    # COMMANDS
    # --------------------------------------------------------

    @app_commands.command(
        name="promote",
        description="Promote a member to the next rank in the server's role hierarchy."
    )
    @app_commands.describe(user="The member to promote.")
    @app_commands.guild_only()
    async def promote(self, interaction: discord.Interaction, user: discord.Member):
        await self._run(interaction, user, direction=1)

    @app_commands.command(
        name="demote",
        description="Demote a member to the previous rank in the server's role hierarchy."
    )
    @app_commands.describe(user="The member to demote.")
    @app_commands.guild_only()
    async def demote(self, interaction: discord.Interaction, user: discord.Member):
        await self._run(interaction, user, direction=-1)


async def setup(bot):
    await bot.add_cog(Ranks(bot))
