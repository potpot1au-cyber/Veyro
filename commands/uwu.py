# commands/uwu.py
# VEXOR - UWU / KAWAII-NYAA EXPERIENCE
# discord.py 2.x
#
# Single Cog, forced-target webhook relay (enable_uwu/disable_uwu/on_message).
# Every feature is reachable only as a slash command. Active targets are
# persisted to SQLite (uwu_targets table) so they survive a bot restart.

import os
import re
import time
import random
import sqlite3
import discord
from datetime import datetime, timezone
from discord.ext import commands
from discord import app_commands


DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")


# ============================================================
# APPEARANCE (matches the Vexor • <Module> embed style used
# elsewhere in this bot, e.g. commands/economy.py)
# ============================================================

COLOR = discord.Color.from_rgb(255, 173, 206)   # soft kawaii pink
GOLD = discord.Color.gold()


def make_embed(title, description=None, color=COLOR):
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=datetime.now(timezone.utc)
    )
    embed.set_footer(text="Vexor • UwU")
    return embed


# ============================================================
# WORD BANKS
# ============================================================

EXPRESSIONS = [
    "nya~", "nyaa", "mew", "meww", "uwu", "owo", "rawr", "purr~", "hehe",
    "kyaa", "senpai", "baka", "cutie", "wawa", "eep", "nom nom", "blep",
    "mlem", "nyahehe", ">:3",
]

KAOMOJI = [
    "(=^･ω･^=)", "(´• ω •`)", "(｡•́‿•̀｡)", "(≧◡≦)", "ʕ•ᴥ•ʔ", "(•ω•)",
    "(｡♥‿♥｡)", "٩(◕‿◕｡)۶", "( ﾟヮﾟ)", "(＾• ω •＾)", "(｡>﹏<｡)", "(*^ω^*)",
]

CUTE_COMPLIMENTS = [
    "yuw'we such a cutie, nya~ {kao}",
    "sumbody cuww dis sweet shouldn't be awwowed, owo",
    "*boops yur nose* b-baka, don't be so pwecious! {kao}",
    "senpai noticed yu~ nyahehe",
    "yuw vibes awe immaculate today, purr~",
    "waww, {kao} absowutewy wadiant today!",
    "*tail wags fuwiouswy* hehe, yuw just da best",
    "10/10 wouwd pwotecc, {kao}",
    "yu make my widdle heart go doki doki, kyaa",
    "cutie awewt! cutie awewt! {kao} rawr",
    "nom nom nom, eating up aww dat good enewgy yu got, mlem",
    ">:3 caught yu being adowabwe again",
    "not to be dwamatic but yuw pwesence is a giftie, wawa",
    "*blep* yu get da officiaw sentinew seaw of cuteness, {kao}",
]

FUN_MESSAGES = [
    ("A wild kitten appears!", "{kao} nya~ it bwings yu good vibes and a free headpat."),
    ("Secret transmission received", "psst... senpai says yuw doing gweat today, uwu {kao}"),
    ("System diagnostics: 200% cute", "scan compwete. verdict: unbeawabwy pwecious. {kao}"),
    ("Incoming cuddle pile", "*piles of fluff appeaw out of nowhewe* mlem mlem mlem {kao}"),
    ("Mysterious fortune cookie", "yuw next message wiww be 12% mowe adowable. guawanteed. {kao}"),
    ("Tiny dragon sneeze", "*pfft* rawr! ...sowwy, got a wittle too excited dewe {kao}"),
    ("Random nyaa broadcast", "attention aww units: operation cuteness is a success. {kao}"),
    ("Blep detected", "scientists awe stiww twying to figuwe out why dat's so funny. blep. {kao}"),
]

RARE_EVENTS = [
    (
        "✨ LEGENDARY NYAA EVENT ✨",
        "da cosmic cat has descended fwom da heavens to bwess dis sewvew.\n"
        "aww who witness dis awe granted +100% cuteness fow da next 5 minutes (unofficiaw, unenfowceable, but spirituawwy twue).",
    ),
    (
        "🌟 RARE: The Great Purrification",
        "a shower of hearts and kaomoji wains down fwom above.\n"
        "{kao} {kao} {kao} — yuw sewver has been offiaciawwy nyaa-tified.",
    ),
    (
        "💫 JACKPOT: Senpai Noticed You",
        "against aww odds, senpai actuawwy noticed. dis is not a dwiww.\n"
        "screenshot dis moment, it won't happen again (pwobabwy).",
    ),
]

REACTION_EMOJI = ["🐾", "😳", "💖", "✨", "🫶", "😽", "🩷"]

REACTION_TRIGGER_WORDS = (
    "nya", "nyaa", "uwu", "owo", "mew", "meww", "rawr", "senpai", "kyaa",
    "blep", "mlem", "purr",
)

# Base replacements - extended from the original list. Longest/most
# specific phrases first so shorter overlapping patterns don't clobber them.
WORD_REPLACEMENTS = {
    r"\bstop\b": "stawp",
    r"\bthis\b": "thus",
    r"\bthat\b": "dat",
    r"\bthe\b": "da",
    r"\byou're\b": "yuw'we",
    r"\byou\b": "yu",
    r"\byour\b": "yur",
    r"\blove\b": "wuv",
    r"\bhello\b": "hewwo",
    r"\bhi\b": "hai",
    r"\bno\b": "nu",
    r"\bokay\b": "okie",
    r"\bok\b": "okie",
    r"\bplease\b": "pwease",
    r"\bfriend\b": "fwend",
    r"\breally\b": "weawwy",
    r"\bvery\b": "vewy",
    r"\bsorry\b": "sowwy",
    r"\blittle\b": "wittle",
    r"\bcute\b": "cuwt",
    r"\byes\b": "yus",
    r"\bgood\b": "gud",
}


# ============================================================
# TEXT TRANSFORM
# ============================================================

def _sprinkle(text, chance=0.5):
    """Randomly tack on an expression from the word bank."""
    if random.random() < chance:
        text = f"{text} {random.choice(EXPRESSIONS)}"
    return text


def uwuify(text, *, decorate=True):
    """Core uwu-ification. decorate=True adds the random expression/kaomoji
    flourishes used by the fun commands; decorate=False keeps it closer to
    the original plain conversion for places that want a quieter result."""
    for pattern, replacement in WORD_REPLACEMENTS.items():
        text = re.sub(pattern, replacement, text, flags=re.I)

    text = text.translate(str.maketrans({
        "r": "w", "l": "w",
        "R": "W", "L": "W"
    }))

    text = re.sub(r"!+", lambda m: m.group(0) + " >w<" if random.random() < 0.3 else m.group(0), text)

    if decorate:
        text = _sprinkle(text, chance=0.6)
        if random.random() < 0.25:
            text = f"{text} {random.choice(KAOMOJI)}"
    else:
        text = f"{text} UwU"

    return text


class Uwu(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        self.webhook_cache = {}
        self._reaction_cooldowns = {}  # channel_id -> last reaction timestamp

        with sqlite3.connect(DB_PATH) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS uwu_targets (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                )
            """)

        self.active_targets = self._load_targets()

    # kept for backwards compatibility with anything that calls self.uwuify directly
    def uwuify(self, text):
        return uwuify(text, decorate=False)

    # =====================================
    # PERSISTENCE
    # =====================================

    def _load_targets(self):
        targets = {}

        with sqlite3.connect(DB_PATH) as db:
            rows = db.execute(
                "SELECT guild_id, user_id FROM uwu_targets"
            ).fetchall()

        for guild_id, user_id in rows:
            targets.setdefault(guild_id, set()).add(user_id)

        return targets

    def _persist_enable(self, guild_id, user_id):
        with sqlite3.connect(DB_PATH) as db:
            db.execute("""
                INSERT OR IGNORE INTO uwu_targets (guild_id, user_id)
                VALUES (?, ?)
            """, (guild_id, user_id))

    def _persist_disable(self, guild_id, user_id):
        with sqlite3.connect(DB_PATH) as db:
            db.execute("""
                DELETE FROM uwu_targets
                WHERE guild_id=? AND user_id=?
            """, (guild_id, user_id))

    async def get_webhook(self, channel):
        webhook = self.webhook_cache.get(channel.id)

        if webhook:
            try:
                await webhook.fetch()
                return webhook
            except discord.HTTPException:
                self.webhook_cache.pop(channel.id, None)

        webhooks = await channel.webhooks()
        webhook = discord.utils.get(webhooks, name="UWU Relay")

        if webhook is None:
            webhook = await channel.create_webhook(
                name="UWU Relay",
                reason="UWU message relay"
            )

        self.webhook_cache[channel.id] = webhook
        return webhook

    # =====================================
    # SHARED UWU FUNCTIONS (unchanged behavior)
    # =====================================

    async def enable_uwu(self, guild, user):
        if user.bot:
            return False, "Bots cannot be UWU targets."

        targets = self.active_targets.setdefault(guild.id, set())

        if user.id in targets:
            return False, f"{user.display_name} already has UWU enabled."

        targets.add(user.id)
        self._persist_enable(guild.id, user.id)
        return True, f"UWU mode activated for **{user.display_name}**."

    async def disable_uwu(self, guild, user):
        targets = self.active_targets.get(guild.id, set())

        if user.id not in targets:
            return False, f"{user.display_name} doesn't have UWU enabled."

        targets.discard(user.id)
        self._persist_disable(guild.id, user.id)
        return True, f"UWU mode disabled for **{user.display_name}**."

    # =====================================
    # NEW: FUN / KAWAII HELPERS
    # =====================================

    def _build_fun_embed(self):
        """Picks between a normal fun message and (rarely) a rare event."""
        if random.random() < 0.05:
            title, desc = random.choice(RARE_EVENTS)
            desc = desc.format(kao=random.choice(KAOMOJI))
            embed = make_embed(title, desc, color=GOLD)
        else:
            title, desc = random.choice(FUN_MESSAGES)
            desc = desc.format(kao=random.choice(KAOMOJI))
            embed = make_embed(f"{random.choice(EXPRESSIONS)} {title}", desc)
        return embed

    def _build_compliment_embed(self, target):
        line = random.choice(CUTE_COMPLIMENTS).format(kao=random.choice(KAOMOJI))
        embed = make_embed(
            f"{random.choice(EXPRESSIONS)} Compliment incoming!",
            f"{target.mention} {line}"
        )
        return embed

    # =====================================
    # SLASH COMMANDS
    # =====================================

    @app_commands.command(name="uwu", description="A random kawaii moment, or UWU-ify a member's messages.")
    @app_commands.describe(user="(Optional, needs Manage Messages) The member to UWU-ify.")
    @app_commands.guild_only()
    async def uwu_slash(self, interaction: discord.Interaction, user: discord.Member = None):
        if user is None:
            await interaction.response.send_message(embed=self._build_fun_embed())
            return

        if not interaction.channel.permissions_for(interaction.user).manage_messages:
            await interaction.response.send_message(
                "yu need da **Manage Messages** permission fow dat, baka. >:3", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        _, result = await self.enable_uwu(interaction.guild, user)
        await interaction.followup.send(result, ephemeral=True)

    @app_commands.command(name="unuwu", description="Disable UWU mode.")
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.guild_only()
    async def unuwu_slash(self, interaction: discord.Interaction, user: discord.Member):
        await interaction.response.defer(ephemeral=True)
        _, result = await self.disable_uwu(interaction.guild, user)
        await interaction.followup.send(result, ephemeral=True)

    @app_commands.command(name="uwustatus", description="List active UWU targets.")
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.guild_only()
    async def uwu_status_slash(self, interaction: discord.Interaction):
        targets = self.active_targets.get(interaction.guild_id, set())

        names = [
            f"• {member.display_name}"
            for user_id in targets
            if (member := interaction.guild.get_member(user_id))
        ]

        await interaction.response.send_message(
            "**Active UWU targets:**\n" + "\n".join(names)
            if names else "No active UWU targets.",
            ephemeral=True
        )

    @app_commands.command(name="uwucompliment", description="Send a cute compliment to yourself or someone else.")
    @app_commands.describe(user="Who to compliment (defaults to you).")
    @app_commands.guild_only()
    async def uwu_compliment_slash(self, interaction: discord.Interaction, user: discord.Member = None):
        target = user or interaction.user
        await interaction.response.send_message(embed=self._build_compliment_embed(target))

    @app_commands.command(name="uwutranslate", description="Translate text into UwU-speak.")
    @app_commands.describe(text="The text to translate.")
    async def uwu_translate_slash(self, interaction: discord.Interaction, text: str):
        converted = uwuify(text)
        embed = make_embed("Nyaa-Translator", None)
        embed.add_field(name="Original", value=text[:1024], inline=False)
        embed.add_field(name="UwU-ified", value=converted[:1024], inline=False)
        await interaction.response.send_message(embed=embed)

    # =====================================
    # MESSAGE LISTENER
    # =====================================

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or not message.guild or message.webhook_id:
            return

        # --- funny reactions: small chance of a cute reaction when someone
        # organically uses one of the trigger words, independent of forced
        # UWU targets. Cooldown per-channel so this never spams. ---
        lowered = message.content.lower()
        if any(word in lowered for word in REACTION_TRIGGER_WORDS):
            last = self._reaction_cooldowns.get(message.channel.id, 0)
            if time.time() - last > 30 and random.random() < 0.35:
                self._reaction_cooldowns[message.channel.id] = time.time()
                try:
                    await message.add_reaction(random.choice(REACTION_EMOJI))
                except discord.HTTPException:
                    pass

        # --- forced UWU relay (original behavior, unchanged) ---
        if message.author.id not in self.active_targets.get(message.guild.id, set()):
            return

        if not message.content.strip():
            return

        if not isinstance(message.channel, discord.TextChannel):
            return

        ctx = await self.bot.get_context(message)

        if ctx.valid:
            return

        permissions = message.channel.permissions_for(message.guild.me)

        if not all([
            permissions.manage_webhooks,
            permissions.send_messages,
            permissions.manage_messages
        ]):
            return

        try:
            webhook = await self.get_webhook(message.channel)
            converted = uwuify(message.content)

            await message.delete()

            await webhook.send(
                content=converted,
                username=message.author.display_name,
                avatar_url=message.author.display_avatar.url,
                allowed_mentions=discord.AllowedMentions.none()
            )

        except discord.Forbidden:
            print("UWU: Missing permissions.")

        except discord.HTTPException as error:
            print(f"UWU relay error: {error}")


async def setup(bot):
    await bot.add_cog(Uwu(bot))
