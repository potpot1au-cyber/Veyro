"""
Lets the bot owner use /aienable and /aidisable in any server the bot is in,
even without the Administrator permission. Server administrators can still
use them as before.

Loads after ai_chat.py (extensions load in alphabetical order).
"""

import logging

import discord

logger = logging.getLogger("Veyro.AIOwnerAccess")


async def admin_or_bot_owner(interaction: discord.Interaction) -> bool:
    if interaction.permissions.administrator:
        return True

    return await interaction.client.is_owner(interaction.user)


async def setup(bot):
    for name in ("aienable", "aidisable"):
        command = bot.tree.get_command(name)

        if command is None:
            logger.warning("/%s is not loaded; owner access not applied.", name)
            continue

        # Replace the admin-only check with "admin OR bot owner".
        command.checks = [admin_or_bot_owner]
