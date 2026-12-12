
import os
import random
import sqlite3
from pathlib import Path

import discord
from discord.ext import commands


# ============================================================
# QUESTIONS AND DARES
# ============================================================

TRUTHS = [
    "What's your most embarrassing moment?",
    "Have you ever lied to get out of trouble?",
    "Who was your first online friend?",
    "What's your weirdest habit?",
    "Have you ever stalked someone's profile?",
    "What's the funniest thing you've done accidentally?",
    "What's your biggest gaming failure?",
    "Have you ever pretended to understand something?",
    "What's your most useless talent?",
    "Who in this server would survive a zombie apocalypse?",
    "What's the strangest dream you remember?",
    "Have you ever sent a message to the wrong person?",
    "What's something you're secretly proud of?",
    "What's your biggest pet peeve?",
    "What's the funniest nickname you've ever had?",
    "If you could switch lives with someone for one day, who?",
    "What's your most irrational fear?",
    "What's one thing you wish you were better at?",
    "What's the most ridiculous excuse you've ever made?",
    "What's a secret skill nobody expects you to have?"
]

DARES = [
    "Talk like a robot for your next 5 messages.",
    "Change your nickname to Professional Potato for 10 minutes.",
    "Send a message using only emojis.",
    "Compliment three people in the server.",
    "Write a dramatic speech about a potato.",
    "Describe yourself using exactly three words.",
    "Speak entirely in questions for 3 messages.",
    "Make up a new word and define it.",
    "Send a completely random fun fact.",
    "Pretend you're a news reporter for 2 messages.",
    "Write your username backwards.",
    "Give yourself a ridiculous royal title.",
    "Describe your day as a movie trailer.",
    "Make a poem about Discord.",
    "Type a sentence without using the letter E.",
    "Explain why you're secretly a potato.",
    "Invent a fictional country and its national anthem title.",
    "Write a fake advertisement for water.",
    "Respond to the next message like a medieval king.",
    "Create a ridiculous conspiracy theory about bananas."
]


# ============================================================
# DATABASE
# ============================================================

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")


def get_random_prompt(guild_id: int, category: str):
    prompts = TRUTHS if category == "truth" else DARES

    connection = sqlite3.connect(DB_PATH)

    try:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS truth_dare_used (
                guild_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                prompt_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, category, prompt_id)
            )
        """)

        connection.execute("BEGIN IMMEDIATE")

        used = {
            row[0] for row in connection.execute(
                """
                SELECT prompt_id
                FROM truth_dare_used
                WHERE guild_id = ? AND category = ?
                """,
                (guild_id, category)
            ).fetchall()
        }

        available = [
            i for i in range(len(prompts))
            if i not in used
        ]

        # Reset only when the entire category is exhausted.
        if not available:
            connection.execute(
                """
                DELETE FROM truth_dare_used
                WHERE guild_id = ? AND category = ?
                """,
                (guild_id, category)
            )

            available = list(range(len(prompts)))

        selected = random.choice(available)

        connection.execute(
            """
            INSERT INTO truth_dare_used
            (guild_id, category, prompt_id)
            VALUES (?, ?, ?)
            """,
            (guild_id, category, selected)
        )

        connection.commit()

        return prompts[selected]

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()


# ============================================================
# GAME VIEW
# ============================================================

class TruthOrDareView(discord.ui.View):

    def __init__(self, player_id: int, guild_id: int):
        super().__init__(timeout=180)

        self.player_id = player_id
        self.guild_id = guild_id

    async def interaction_check(self, interaction):
        if interaction.user.id != self.player_id:
            await interaction.response.send_message(
                "This isn't your game! Start your own with `/truthordare`.",
                ephemeral=True
            )
            return False

        return True

    async def show_prompt(self, interaction, category):

        try:
            prompt = get_random_prompt(
                self.guild_id,
                category
            )

            embed = discord.Embed(
                title=(
                    "💬 TRUTH"
                    if category == "truth"
                    else "🎯 DARE"
                ),
                description=f"**{prompt}**",
                color=(
                    discord.Color.blue()
                    if category == "truth"
                    else discord.Color.orange()
                )
            )

            embed.set_footer(
                text="Choose another prompt or end the game."
            )

            await interaction.response.edit_message(
                embed=embed,
                view=PromptView(
                    self.player_id,
                    self.guild_id
                )
            )

        except Exception:
            await interaction.response.send_message(
                "Something went wrong while generating the prompt.",
                ephemeral=True
            )

    @discord.ui.button(
        label="Truth",
        emoji="💬",
        style=discord.ButtonStyle.primary
    )
    async def truth_button(self, interaction, button):
        await self.show_prompt(interaction, "truth")

    @discord.ui.button(
        label="Dare",
        emoji="🎯",
        style=discord.ButtonStyle.danger
    )
    async def dare_button(self, interaction, button):
        await self.show_prompt(interaction, "dare")


# ============================================================
# PROMPT VIEW
# ============================================================

class PromptView(discord.ui.View):

    def __init__(self, player_id: int, guild_id: int):
        super().__init__(timeout=180)

        self.player_id = player_id
        self.guild_id = guild_id

    async def interaction_check(self, interaction):

        if interaction.user.id != self.player_id:
            await interaction.response.send_message(
                "Only the player who started this game can control it.",
                ephemeral=True
            )
            return False

        return True

    async def next_prompt(self, interaction, category):

        try:
            prompt = get_random_prompt(
                self.guild_id,
                category
            )

            embed = discord.Embed(
                title=(
                    "💬 TRUTH"
                    if category == "truth"
                    else "🎯 DARE"
                ),
                description=f"**{prompt}**",
                color=(
                    discord.Color.blue()
                    if category == "truth"
                    else discord.Color.orange()
                )
            )

            embed.set_footer(
                text="No repeats until the category is exhausted."
            )

            await interaction.response.edit_message(
                embed=embed,
                view=self
            )

        except Exception:
            await interaction.response.send_message(
                "Failed to generate another prompt.",
                ephemeral=True
            )

    @discord.ui.button(
        label="Another Truth",
        emoji="💬",
        style=discord.ButtonStyle.primary
    )
    async def another_truth(self, interaction, button):
        await self.next_prompt(interaction, "truth")

    @discord.ui.button(
        label="Another Dare",
        emoji="🎯",
        style=discord.ButtonStyle.danger
    )
    async def another_dare(self, interaction, button):
        await self.next_prompt(interaction, "dare")

    @discord.ui.button(
        label="End Game",
        emoji="✖️",
        style=discord.ButtonStyle.secondary
    )
    async def end_game(self, interaction, button):

        embed = discord.Embed(
            title="🏁 Game Ended",
            description="Thanks for playing Truth or Dare!",
            color=discord.Color.dark_grey()
        )

        await interaction.response.edit_message(
            embed=embed,
            view=None
        )

        self.stop()


# ============================================================
# COG
# ============================================================

class TruthOrDare(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    async def cog_check(self, ctx):
        """This cog's command stays a hybrid_command internally (so it keeps
        using ctx the same way), but is now reachable only as a slash
        command - text-prefix invocation is rejected here."""
        if ctx.interaction is None:
            raise commands.CheckFailure(
                f"This command is slash-only now - use `/{ctx.command.qualified_name}` instead."
            )
        return True

    @commands.hybrid_command(
        name="truthordare",
        aliases=["tod"],
        description="Play Truth or Dare!"
    )
    @commands.guild_only()
    async def truthordare(self, ctx):

        embed = discord.Embed(
            title="🎲 TRUTH OR DARE",
            description=(
                f"Welcome, {ctx.author.mention}!\n\n"
                "Choose your challenge below.\n\n"
                "💬 **Truth** — Answer a random question.\n"
                "🎯 **Dare** — Complete a random challenge.\n\n"
                "Questions and dares won't repeat "
                "until their respective pools are exhausted."
            ),
            color=discord.Color.purple()
        )

        embed.set_footer(
            text="Vexor • Truth or Dare"
        )

        view = TruthOrDareView(
            ctx.author.id,
            ctx.guild.id
        )

        await ctx.send(
            embed=embed,
            view=view
        )


# ============================================================
# EXTENSION SETUP
# ============================================================

async def setup(bot):
    await bot.add_cog(TruthOrDare(bot))
