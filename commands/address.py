
import random
import discord

from discord import app_commands
from discord.ext import commands


COUNTRIES = [
    "Japan", "Philippines", "South Korea",
    "United States", "Canada", "Germany",
    "France", "Brazil", "Australia",
    "United Kingdom", "Singapore", "Italy"
]

CITIES = [
    "Exampleville", "Nowhere City",
    "Placeholder Town", "Randomville",
    "Fictional City"
]

STREETS = [
    "404 Fictional Avenue",
    "123 Pretend Street",
    "999 Imaginary Road",
    "42 Example Boulevard",
    "777 NotReal Lane"
]

DISTRICTS = [
    "Example District",
    "404 District",
    "Placeholder Heights",
    "Random District"
]

DEVICES = [
    "Samsung Galaxy S26 Ultra",
    "iPhone 17 Pro Max",
    "Google Pixel 10",
    "Gaming PC RTX 5090",
    "iPad Pro",
    "Unknown Nokia Brick"
]

PROVIDERS = [
    "DefinitelyNotYourISP",
    "WiFi.exe",
    "TotallyRealInternet",
    "404 Network",
    "Lagging Enterprises"
]

NETWORKS = [
    "FBI_Van_404",
    "Definitely_Not_WiFi",
    "Free_Internet_Maybe",
    "Lagging_Router",
    "Vexor_Network",
    "NotYourNeighborsWiFi"
]

PASSWORDS = [
    "DragonPizza_8392",
    "DefinitelyFake_123",
    "NotARealPassword_404",
    "WifiGoesBrrr_777",
    "VexorTroll_2026"
]


def generate_profile():

    return {
        "country": random.choice(COUNTRIES),
        "address": (
            f"{random.choice(STREETS)}, "
            f"{random.choice(DISTRICTS)}, "
            f"{random.choice(CITIES)}"
        ),
        "device": random.choice(DEVICES),
        "provider": random.choice(PROVIDERS),
        "network": random.choice(NETWORKS),
        "password": random.choice(PASSWORDS)
    }


def make_embed(user, data):

    embed = discord.Embed(
        title="📡 Vexor | Address Lookup",
        description=(
            f"**Target:** {user.mention}\n\n"
            "Here are the results from Vexor's address generator."
        ),
        color=discord.Color.blurple()
    )

    embed.add_field(
        name="📍 Address",
        value=f"`{data['address']}`",
        inline=False
    )

    embed.add_field(
        name="🌐 Country",
        value=data["country"],
        inline=True
    )

    embed.add_field(
        name="📱 Device",
        value=data["device"],
        inline=True
    )

    embed.add_field(
        name="🏢 Internet Provider",
        value=data["provider"],
        inline=False
    )

    embed.add_field(
        name="📶 WiFi Network",
        value=f"`{data['network']}`",
        inline=True
    )

    embed.add_field(
        name="🔑 WiFi Password",
        value=f"`{data['password']}`",
        inline=True
    )

    embed.set_thumbnail(url=user.display_avatar.url)

    embed.set_footer(
        text="Vexor Troll System • All generated information is fictional"
    )

    return embed


def is_moderator(member):

    permissions = member.guild_permissions

    return (
        permissions.administrator
        or permissions.moderate_members
    )


class Address(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="address",
        description="Generate a fictional address profile for a user."
    )
    @app_commands.describe(
        user="User to generate a fictional profile for"
    )
    async def address(
        self,
        interaction: discord.Interaction,
        user: discord.Member
    ):

        if not is_moderator(interaction.user):
            return await interaction.response.send_message(
                "⛔ You need Moderate Members permission to use this command.",
                ephemeral=True
            )

        await interaction.response.send_message(
            embed=make_embed(user, generate_profile()),
            allowed_mentions=discord.AllowedMentions.none()
        )


async def setup(bot):
    await bot.add_cog(Address(bot))
