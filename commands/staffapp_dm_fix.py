"""Lets reviewers Accept or Deny staff applications from their DMs.

A DM button press has no server attached, so this looks up the application's
server and the reviewer's membership there, then runs the normal handler in
commands/tickets.py, including its permission check.
"""

import logging
from types import SimpleNamespace

from discord.ext import commands

logger = logging.getLogger("Vexor.staffapp_dm_fix")


def patch(module):
    view = module.StaffApplicationReview

    if getattr(view, "_dm_patched", False):
        return

    original = view._handle_decision

    async def handle(self, interaction, decision):
        if interaction.guild is None:
            application = module.get_application(self.app_id)
            guild = (
                interaction.client.get_guild(application["guild_id"])
                if application else None
            )
            member = guild.get_member(interaction.user.id) if guild else None

            if member:
                interaction = SimpleNamespace(
                    guild=guild,
                    user=member,
                    client=interaction.client,
                    response=interaction.response,
                    message=interaction.message
                )
            else:
                return await interaction.response.send_message(
                    "I couldn't confirm that you can review this application.",
                    ephemeral=True
                )

        await original(self, interaction, decision)

    view._handle_decision = handle
    view._dm_patched = True
    logger.info("Staff application DM review enabled.")


class StaffAppDMFix(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        # Covers reloading this file while the bot is already running.
        if self.bot.is_ready():
            self.apply()

    @commands.Cog.listener()
    async def on_ready(self):
        # By now every extension has loaded, whatever the load order.
        self.apply()

    def apply(self):
        module = self.bot.extensions.get("commands.tickets")

        if module:
            patch(module)
        else:
            logger.warning("commands.tickets is not loaded; DM fix skipped.")


async def setup(bot):
    await bot.add_cog(StaffAppDMFix(bot))
