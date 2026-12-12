
import discord
from discord.ext import commands
from discord import app_commands


DASHBOARD_URL = "https://veyro-ulus.onrender.com/dashboard#/servers"


class Dashboard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def send_dashboard(self, interaction):
        embed = discord.Embed(
            title="🌐 Official Dashboard",
            description=(
                "Welcome to the official Mikury Bot dashboard!\n\n"
                "Manage and monitor your server through our "
                "official web dashboard.\n\n"
                "Click the button below to get started."
            ),
            color=discord.Color.from_rgb(105, 75, 220)
        )

        embed.set_footer(
            text="Mikury Bot • Official Dashboard"
        )

        view = discord.ui.View(timeout=None)
        view.add_item(
            discord.ui.Button(
                label="Open Official Dashboard",
                emoji="🌐",
                style=discord.ButtonStyle.link,
                url=DASHBOARD_URL
            )
        )

        await interaction.response.send_message(embed=embed, view=view)

    @app_commands.command(
        name="dashboard",
        description="Open the official Mikury Bot dashboard."
    )
    async def dashboard(self, interaction: discord.Interaction):
        await self.send_dashboard(interaction)


async def setup(bot):
    await bot.add_cog(Dashboard(bot))
