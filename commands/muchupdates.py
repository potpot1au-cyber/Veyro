
import discord
from discord import app_commands
from discord.ext import commands
from datetime import datetime, timezone

# Config-table keys (guild_id=0 => global, not tied to one server, since the
# bot owner manages this once for the whole bot). Persisted through the same
# SQLite `config` table every other dashboard setting uses, so it survives
# bot restarts and redeploys without any extra files.
MUCH_CATEGORY_NAME = "Much"
MUCH_CHANNEL_NAME = "much-update"
CFG_CHANNEL_ID = "muchupdate_channel_id"
CFG_GUILD_ID = "muchupdate_guild_id"


def is_bot_owner():
    """
    app_commands has no built-in owner-only check (that only exists on
    `discord.ext.commands` for prefix commands, as `commands.is_owner()`),
    so this replicates it for a slash command using `Client.is_owner`,
    which already understands both a single bot owner and a team.
    """
    async def predicate(interaction: discord.Interaction) -> bool:
        if not await interaction.client.is_owner(interaction.user):
            raise app_commands.CheckFailure(
                "This command is restricted to the bot owner."
            )
        return True

    return app_commands.check(predicate)


class UpdateModal(discord.ui.Modal):
    def __init__(self, channel, owner_id: int):
        super().__init__(title="Publish What's New")

        self.channel = channel
        self.owner_id = owner_id

        self.update_text = discord.ui.TextInput(
            label="What's New?",
            placeholder="Write your latest updates, upgrades and fixes...",
            style=discord.TextStyle.paragraph,
            max_length=2000,
            required=True
        )

        self.add_item(self.update_text)

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "❌ This command is restricted to the bot owner.",
                ephemeral=True
            )
            return

        bot = interaction.client

        embed = discord.Embed(
            title="✨ What's New",
            description=self.update_text.value,
            color=discord.Color.from_rgb(220, 35, 55),
            timestamp=datetime.now(timezone.utc)
        )

        embed.set_author(
            name=bot.user.name,
            icon_url=bot.user.display_avatar.url
        )

        embed.set_footer(
            text="Much • Official Update"
        )

        try:
            await self.channel.send(embed=embed)

            await interaction.response.send_message(
                f"✅ Update successfully published in {self.channel.mention}!",
                ephemeral=True
            )

        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ I don't have permission to send messages or embeds in that channel.",
                ephemeral=True
            )

        except discord.HTTPException:
            await interaction.response.send_message(
                "❌ Discord couldn't publish the update. Please try again.",
                ephemeral=True
            )

        except AttributeError:
            await interaction.response.send_message(
                "❌ That channel could not be resolved. Please try again.",
                ephemeral=True
            )


class UpdateChannelView(discord.ui.View):
    def __init__(self, owner_id: int, cog=None):
        super().__init__(timeout=120)

        self.owner_id = owner_id
        self.cog = cog

        self.channel_select = discord.ui.ChannelSelect(
            placeholder="Choose an update channel...",
            channel_types=[discord.ChannelType.text],
            min_values=1,
            max_values=1
        )

        self.channel_select.callback = self.select_channel
        self.add_item(self.channel_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "❌ This command is restricted to the bot owner.",
                ephemeral=True
            )
            return False

        return True

    async def select_channel(self, interaction: discord.Interaction):
        raw_channel = self.channel_select.values[0]

        # ChannelSelect.values gives back a partial AppCommandChannel/
        # AppCommandThread, not the real channel object, so it has no
        # .send(). Resolve it from cache first, falling back to an API
        # fetch so the modal always gets a real, sendable channel.
        channel = raw_channel.resolve() or await raw_channel.fetch()

        # Remember this pick for next time (dashboard shows it too) without
        # changing anything about how the update itself gets published.
        if self.cog is not None and isinstance(channel, discord.TextChannel):
            self.cog.save_channel(channel)

        await interaction.response.send_modal(
            UpdateModal(channel, self.owner_id)
        )


class MuchUpdate(commands.Cog):
    def __init__(self, bot, get_config=None, set_config=None):
        self.bot = bot
        # Optional config accessors wired in from main.py (same `config`
        # SQLite table the dashboard and other cogs use). When present, the
        # dashboard-selected update channel is remembered across restarts.
        self._get_config = get_config
        self._set_config = set_config

    # ----------------------------------------------------------------
    # Persistence helpers (used by both the slash command's remembered
    # default and the dashboard integration below).
    # ----------------------------------------------------------------

    def get_saved_channel(self) -> discord.TextChannel | None:
        """The channel configured from the dashboard (or a previous
        /muchupdate run), resolved against the live cache. Returns None if
        nothing is saved or the channel no longer exists."""
        if not self._get_config:
            return None

        raw = self._get_config(0, CFG_CHANNEL_ID, None)

        if not raw:
            return None

        try:
            channel = self.bot.get_channel(int(raw))
        except (TypeError, ValueError):
            return None

        return channel if isinstance(channel, discord.TextChannel) else None

    def save_channel(self, channel: discord.TextChannel) -> None:
        if not self._set_config:
            return

        self._set_config(0, CFG_CHANNEL_ID, channel.id)
        self._set_config(0, CFG_GUILD_ID, channel.guild.id)

    @staticmethod
    def _announcement_overwrites(guild: discord.Guild) -> dict:
        """Read-only for everyone: members can see and read, but not chat.
        This is an announcement channel, so nobody but the bot should post in it."""
        return {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                add_reactions=True,
                create_public_threads=False,
                create_private_threads=False,
            )
        }

    async def ensure_much_channel(self, guild: discord.Guild) -> discord.TextChannel:
        """Find-or-create the 'Much' category and #much-update channel in
        `guild`, matching by name so re-running this never duplicates them.
        Always enforces read-only-for-everyone permissions on the channel,
        whether it was just created or already existed."""
        overwrites = self._announcement_overwrites(guild)
        category = discord.utils.get(guild.categories, name=MUCH_CATEGORY_NAME)

        if category is None:
            category = await guild.create_category(
                MUCH_CATEGORY_NAME,
                overwrites=overwrites,
                reason="MuchUpdate dashboard setup"
            )

        channel = discord.utils.get(
            category.text_channels, name=MUCH_CHANNEL_NAME
        ) or discord.utils.get(guild.text_channels, name=MUCH_CHANNEL_NAME)

        if channel is None:
            channel = await guild.create_text_channel(
                MUCH_CHANNEL_NAME,
                category=category,
                overwrites=overwrites,
                topic="Official bot updates, published with /muchupdate.",
                reason="MuchUpdate dashboard setup"
            )
        else:
            if channel.category_id != category.id:
                await channel.edit(category=category, reason="MuchUpdate dashboard setup")

            # Re-running setup (or finding a pre-existing channel) should still
            # land on "members can see, can't chat" - fix it up either way.
            current = channel.overwrites_for(guild.default_role)
            if current.view_channel is not True or current.send_messages is not False:
                await channel.set_permissions(
                    guild.default_role,
                    view_channel=True,
                    send_messages=False,
                    reason="MuchUpdate dashboard setup: enforce read-only for everyone"
                )

        return channel

    @app_commands.command(
        name="muchupdate",
        description="Publish an official bot update."
    )
    @is_bot_owner()
    @app_commands.guild_only()
    async def muchupdate(self, interaction: discord.Interaction):
        view = UpdateChannelView(interaction.user.id, cog=self)

        # Pre-select the dashboard-saved channel (if any) so the owner can
        # just hit the pre-filled option instead of picking it every time.
        saved = self.get_saved_channel()

        if saved is not None:
            view.channel_select.placeholder = f"Choose a channel (default: #{saved.name})"

        await interaction.response.send_message(
            "📢 **Choose where to publish the update:**",
            view=view,
            ephemeral=True
        )

    @muchupdate.error
    async def muchupdate_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError
    ):
        if isinstance(error, app_commands.CheckFailure):
            message = "❌ This command is restricted to the bot owner."
        else:
            message = "❌ Something went wrong while running this command."

        if interaction.response.is_done():
            await interaction.followup.send(
                message,
                ephemeral=True
            )
        else:
            await interaction.response.send_message(
                message,
                ephemeral=True
            )


async def setup(bot):
    # get_config/set_config are attached to the bot instance by main.py
    # (same accessors the dashboard uses) so this cog can persist the
    # chosen update channel without needing its own storage file.
    await bot.add_cog(MuchUpdate(
        bot,
        get_config=getattr(bot, "get_config", None),
        set_config=getattr(bot, "set_config", None),
    ))
