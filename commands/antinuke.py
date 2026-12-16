class LogChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, parent: "MainPanelView"):
        self.parent_view = parent
        super().__init__(
            placeholder="📜 Choose a log channel for incident reports…",
            channel_types=[discord.ChannelType.text],
            min_values=1, max_values=1,
        )

    async def callback(self, interaction: discord.Interaction):
        channel = self.values[0]
        set_log_channel(self.parent_view.guild_id, channel.id)

        confirm_embed = discord.Embed(
            description="🟣 This channel has been set as the **Veyro Anti-Nuke** incident log channel.",
            color=VEYRO_PURPLE,
            timestamp=datetime.now(timezone.utc),
        )
        confirm_embed.set_footer(text=BRAND_FOOTER)
        await self.parent_view.cog._safe(
            lambda: channel.send(embed=confirm_embed, allowed_mentions=discord.AllowedMentions.none()),
            label="confirm-log-channel-set",
        )

        await interaction.response.edit_message(
            embed=build_overview_embed(interaction.guild), view=self.parent_view
        )