class LogChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, parent: "MainPanelView"):
        self.parent_view = parent
        super().__init__(
            placeholder="📜 Choose a log channel for incident reports…",
            channel_types=[discord.ChannelType.text],
            min_values=1, max_values=1,
        )

    async def callback(self, interaction: discord.Interaction):
        selected = self.values[0]
        set_log_channel(self.parent_view.guild_id, selected.id)

        # discord.ui.ChannelSelect returns a lightweight
        # discord.app_commands.AppCommandChannel in self.values, which has
        # no .send() method. Resolve it to a real messageable channel first
        # — via its own .resolve() against the interaction's cache, falling
        # back to the guild's channel cache, then an API fetch — before
        # trying to send the confirmation embed into it.
        real_channel = selected.resolve() if hasattr(selected, "resolve") else selected
        if real_channel is None:
            real_channel = interaction.guild.get_channel(selected.id)
        if real_channel is None:
            real_channel = await self.parent_view.cog._safe(
                lambda: interaction.guild.fetch_channel(selected.id),
                label="resolve-log-channel",
            )
            if real_channel is self.parent_view.cog._FAILED:
                real_channel = None

        if real_channel is not None:
            confirm_embed = discord.Embed(
                description="🟣 This channel has been set as the **Veyro Anti-Nuke** incident log channel.",
                color=VEYRO_PURPLE,
                timestamp=datetime.now(timezone.utc),
            )
            confirm_embed.set_footer(text=BRAND_FOOTER)
            await self.parent_view.cog._safe(
                lambda: real_channel.send(embed=confirm_embed, allowed_mentions=discord.AllowedMentions.none()),
                label="confirm-log-channel-set",
            )

        await interaction.response.edit_message(
            embed=build_overview_embed(interaction.guild), view=self.parent_view
        )