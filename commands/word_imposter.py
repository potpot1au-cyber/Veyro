"""
WORD IMPOSTER
=============
A social deduction party game. The host starts a lobby of exactly 3
players. 2 are secretly made Innocents and told a secret word; 1 is
secretly made the Imposter and told only that they're the Imposter (never
the word). Players take turns giving one-word-at-a-time hints about the
word (the Imposter has to bluff). After everyone's hint, the table votes
out who they think the Imposter is. Get it right and the Imposter gets one
last guess at the word to steal the win; get it wrong and the round
continues with whoever's left, hinting and voting again, until the
Imposter is caught or there's nobody left to vote out.

Self-contained cog, same shape as commands/truth_or_dare.py: its own
make_embed, its own sqlite usage of BOT_DB_PATH, auto-loaded by main.py's
extension loader, no cross-cog imports.
"""

import os
import random
import sqlite3
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

DB_PATH = os.getenv("BOT_DB_PATH", "bot_data.sqlite3")

COLOR = discord.Color.blurple()
COLOR_GOOD = discord.Color.green()
COLOR_BAD = discord.Color.red()
COLOR_WARN = discord.Color.orange()

LOBBY_SIZE = 3
INNOCENT_COUNT = 2
IMPOSTER_COUNT = 1
HINT_TIMEOUT_SECONDS = 180
VOTE_TIMEOUT_SECONDS = 90
LOBBY_TIMEOUT_SECONDS = 120


def make_embed(title, description=None, color=COLOR):
    embed = discord.Embed(title=title, description=description, color=color)
    embed.set_footer(text="Vexor • Word Imposter")
    return embed


# ============================================================
# WORD DATABASE
# 300+ unique words across 12+ categories. Every word appears in exactly
# one category so a (category, word) pair is never ambiguous.
# ============================================================

WORD_CATEGORIES = {
    "Food": [
        "Pizza", "Sushi", "Burger", "Taco", "Pasta", "Pancake", "Waffle",
        "Sandwich", "Burrito", "Dumpling", "Noodles", "Curry", "Omelette",
        "Lasagna", "Nachos", "Pretzel", "Croissant", "Bagel", "Donut",
        "Cupcake", "Brownie", "Pudding", "Popcorn", "Marshmallow",
        "Chocolate", "Caramel", "Honey", "Cinnamon", "Pepperoni",
        "Meatball", "Falafel", "Hummus", "Guacamole", "Ramen", "Dim Sum",
        "Spring Roll", "Quesadilla", "Enchilada", "Risotto", "Gnocchi",
    ],
    "Animals": [
        "Elephant", "Giraffe", "Penguin", "Kangaroo", "Dolphin", "Octopus",
        "Cheetah", "Hedgehog", "Platypus", "Flamingo", "Peacock",
        "Crocodile", "Raccoon", "Squirrel", "Otter", "Koala", "Panda",
        "Rhinoceros", "Hippopotamus", "Chameleon", "Jellyfish", "Lobster",
        "Seahorse", "Armadillo", "Porcupine", "Gorilla", "Orangutan",
        "Meerkat", "Toucan", "Falcon", "Vulture", "Walrus", "Narwhal",
        "Alpaca", "Llama", "Bison", "Wolverine", "Mongoose", "Iguana",
    ],
    "Technology": [
        "Smartphone", "Laptop", "Keyboard", "Monitor", "Headphones",
        "Router", "Printer", "Webcam", "Microchip", "Joystick", "Tablet",
        "Drone", "Robot", "Server", "Firewall", "Algorithm", "Bluetooth",
        "Satellite", "Processor", "Battery", "Charger", "Scanner",
        "Projector", "Microphone", "Speaker", "Console", "Motherboard",
        "Software", "Hardware", "Password", "Antivirus", "Database",
        "Cloud Storage", "Virtual Reality", "Smartwatch", "Hologram",
    ],
    "Countries": [
        "Japan", "Brazil", "Canada", "Egypt", "France", "Germany",
        "India", "Mexico", "Norway", "Thailand", "Kenya", "Iceland",
        "Portugal", "Greece", "Turkey", "Vietnam", "Argentina", "Chile",
        "Morocco", "Finland", "Switzerland", "Indonesia", "Philippines",
        "Peru", "Jamaica", "Scotland", "Ireland", "Austria", "Poland",
        "Nepal", "Mongolia", "Ethiopia", "Cuba", "Fiji", "Malta",
    ],
    "Objects": [
        "Umbrella", "Candle", "Mirror", "Scissors", "Backpack", "Wallet",
        "Telescope", "Compass", "Lantern", "Hammer", "Ladder", "Pillow",
        "Blanket", "Suitcase", "Flashlight", "Magnet", "Anchor", "Bucket",
        "Broom", "Clock", "Calendar", "Envelope", "Notebook", "Stapler",
        "Thermometer", "Binoculars", "Padlock", "Whistle", "Trophy",
        "Kite", "Balloon", "Puzzle", "Chessboard", "Dice", "Marble",
    ],
    "Sports": [
        "Soccer", "Basketball", "Tennis", "Volleyball", "Baseball",
        "Cricket", "Rugby", "Golf", "Boxing", "Wrestling", "Archery",
        "Fencing", "Badminton", "Surfing", "Skateboarding", "Bowling",
        "Snowboarding", "Gymnastics", "Marathon", "Triathlon", "Hockey",
        "Rowing", "Climbing", "Diving", "Skiing", "Curling", "Judo",
        "Karate", "Taekwondo", "Weightlifting", "Darts", "Polo",
    ],
    "Nature": [
        "Mountain", "Volcano", "Waterfall", "Glacier", "Desert", "Forest",
        "Canyon", "Island", "Lagoon", "Tornado", "Rainbow", "Avalanche",
        "Earthquake", "Thunderstorm", "Blizzard", "Meadow", "Swamp",
        "Coral Reef", "Geyser", "Tide Pool", "Aurora", "Comet", "Nebula",
        "Eclipse", "Monsoon", "Oasis", "Sand Dune", "Cave", "Cliff",
        "Jungle", "Tundra", "Savanna", "Plateau", "Fjord",
    ],
    "Entertainment": [
        "Movie", "Concert", "Carnival", "Circus", "Magic Trick",
        "Board Game", "Karaoke", "Fireworks", "Puppet Show", "Musical",
        "Comedy Show", "Video Game", "Theme Park", "Amusement Ride",
        "Costume Party", "Talent Show", "Podcast", "Animation",
        "Documentary", "Festival", "Parade", "Trivia Night", "Arcade",
        "Comic Book", "Photo Booth", "Street Performer", "Film Premiere",
    ],
    "Professions": [
        "Doctor", "Teacher", "Firefighter", "Astronaut", "Chef", "Pilot",
        "Dentist", "Electrician", "Plumber", "Architect", "Journalist",
        "Veterinarian", "Mechanic", "Librarian", "Photographer",
        "Carpenter", "Lawyer", "Scientist", "Musician", "Farmer",
        "Tailor", "Surgeon", "Pharmacist", "Lifeguard", "Detective",
        "Blacksmith", "Beekeeper", "Translator", "Paramedic", "Sculptor",
    ],
    "Transportation": [
        "Bicycle", "Motorcycle", "Train", "Helicopter", "Submarine",
        "Sailboat", "Scooter", "Tram", "Hot Air Balloon", "Canoe",
        "Skateboard", "Rickshaw", "Cable Car", "Ferry", "Monorail",
        "Hovercraft", "Sled", "Gondola", "Jet Ski", "Segway", "Yacht",
        "Freight Truck", "Bullet Train", "Glider", "Cargo Ship",
    ],
    "Household Items": [
        "Toaster", "Blender", "Vacuum Cleaner", "Microwave", "Refrigerator",
        "Dishwasher", "Iron", "Sofa", "Wardrobe", "Curtains", "Rug",
        "Lamp", "Mattress", "Bookshelf", "Mirror Cabinet", "Fan",
        "Air Conditioner", "Washing Machine", "Coffee Maker", "Kettle",
        "Cutting Board", "Frying Pan", "Mop", "Clothesline", "Thermostat",
    ],
    "Fantasy & Mythology": [
        "Dragon", "Wizard", "Mermaid", "Unicorn", "Phoenix", "Vampire",
        "Werewolf", "Goblin", "Fairy", "Centaur", "Griffin", "Sphinx",
        "Minotaur", "Elf", "Dwarf", "Genie", "Ghost", "Witch", "Troll",
        "Kraken", "Pegasus", "Oracle", "Sorcerer", "Titan", "Banshee",
    ],
}

ALL_WORD_ENTRIES = [
    (category, word)
    for category, words in WORD_CATEGORIES.items()
    for word in words
]


def total_word_count():
    return len(ALL_WORD_ENTRIES)


# ============================================================
# WORD SELECTION — no-repeat-until-exhausted, per guild, same pattern
# as commands/truth_or_dare.py's get_random_prompt.
# ============================================================

def _connect():
    connection = sqlite3.connect(DB_PATH)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS word_imposter_used (
            guild_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            word TEXT NOT NULL,
            PRIMARY KEY (guild_id, category, word)
        )
    """)
    return connection


def pick_category_and_word(guild_id: int):
    """Randomly picks a category and secret word for a new round, avoiding
    every (category, word) pair already used in this guild whenever
    possible. Once the whole 300+ word pool has been used, it resets and
    starts cycling again rather than ever refusing to start a game."""
    connection = _connect()
    try:
        connection.execute("BEGIN IMMEDIATE")

        used = {
            (row[0], row[1])
            for row in connection.execute(
                "SELECT category, word FROM word_imposter_used WHERE guild_id = ?",
                (guild_id,),
            ).fetchall()
        }

        available = [entry for entry in ALL_WORD_ENTRIES if entry not in used]

        if not available:
            connection.execute(
                "DELETE FROM word_imposter_used WHERE guild_id = ?",
                (guild_id,),
            )
            available = list(ALL_WORD_ENTRIES)

        category, word = random.choice(available)

        connection.execute(
            "INSERT INTO word_imposter_used (guild_id, category, word) VALUES (?, ?, ?)",
            (guild_id, category, word),
        )
        connection.commit()
        return category, word

    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


# ============================================================
# GAME STATE
# ============================================================

class Player:
    __slots__ = ("member", "role", "alive", "hint")

    def __init__(self, member: discord.Member):
        self.member = member
        self.role = None  # "innocent" | "imposter"
        self.alive = True
        self.hint = None  # this round's submitted hint, cleared each round


class WordImposterGame:
    """One running game, scoped to the channel it was started in. Tracks
    the secret word/category, every player's role and alive status, turn
    order for hints, and the current phase (lobby / hints / voting /
    reveal). A fresh instance is created per game; nothing here is shared
    across games or guilds."""

    def __init__(self, bot, channel: discord.abc.Messageable, host: discord.Member, category: str, word: str):
        self.bot = bot
        self.channel = channel
        self.host = host
        self.category = category
        self.word = word
        self.players: list[Player] = []
        self.turn_index = 0
        self.round_number = 1
        self.votes: dict[int, int] = {}  # voter_id -> target_id
        self.phase = "lobby"  # lobby -> hints -> voting -> (hints again | reveal)
        self.started_at = datetime.now(timezone.utc)

    # -------- player bookkeeping --------

    def alive_players(self):
        return [p for p in self.players if p.alive]

    def get_player(self, user_id: int):
        for p in self.players:
            if p.member.id == user_id:
                return p
        return None

    def imposter(self):
        for p in self.players:
            if p.role == "imposter":
                return p
        return None

    # -------- role assignment --------

    def assign_roles(self):
        """Randomly assigns exactly 1 Imposter and 2 Innocents, independent
        of any previous game - a fresh shuffle every time, never reusing
        last round's assignment order."""
        shuffled = self.players[:]
        random.shuffle(shuffled)
        shuffled[0].role = "imposter"
        for p in shuffled[1:]:
            p.role = "innocent"

    # -------- turn order for the hint phase --------

    def start_hint_round(self):
        self.phase = "hints"
        self.votes.clear()
        for p in self.alive_players():
            p.hint = None
        order = self.alive_players()
        random.shuffle(order)  # different turn order every round, not just every game
        self._turn_order = order
        self.turn_index = 0

    def current_turn_player(self):
        if self.turn_index >= len(self._turn_order):
            return None
        return self._turn_order[self.turn_index]

    def advance_turn(self):
        self.turn_index += 1

    def all_hints_submitted(self):
        return all(p.hint is not None for p in self.alive_players())


# One game per channel at a time.
active_games: dict[int, WordImposterGame] = {}


# ============================================================
# DM HELPERS
# ============================================================

async def _try_dm(member: discord.Member, embed: discord.Embed):
    """Sends a DM, reporting whether it actually went through so the lobby
    can warn the host instead of silently assuming everyone got their
    role - a closed-DMs player would otherwise never learn their word or
    that they're the Imposter."""
    try:
        await member.send(embed=embed)
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False


# ============================================================
# LOBBY VIEW — host opens a lobby, exactly 3 people (host included or
# not) must join before the game can start.
# ============================================================

class LobbyView(discord.ui.View):
    def __init__(self, cog: "WordImposter", host: discord.Member, channel: discord.abc.Messageable):
        super().__init__(timeout=LOBBY_TIMEOUT_SECONDS)
        self.cog = cog
        self.host = host
        self.channel = channel
        self.joined: list[discord.Member] = [host]
        self.message: discord.Message | None = None

    def embed(self):
        names = "\n".join(f"• {m.mention}" for m in self.joined)
        remaining = LOBBY_SIZE - len(self.joined)
        description = (
            f"{self.host.mention} is starting a game of **Word Imposter**!\n\n"
            f"**Players ({len(self.joined)}/{LOBBY_SIZE}):**\n{names}\n\n"
        )
        if remaining > 0:
            description += f"Need **{remaining}** more player(s) to join. Click **Join** below!"
        else:
            description += "Lobby full — starting the game…"
        return make_embed("🕵️ Word Imposter — Lobby", description)

    async def on_timeout(self):
        if active_games.get(self.channel.id) is None:
            return
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                await self.message.edit(
                    embed=make_embed(
                        "🕵️ Word Imposter — Lobby Expired",
                        "Not enough players joined in time. Start a new game with `/wordimposter`.",
                        COLOR_WARN,
                    ),
                    view=self,
                )
            except discord.HTTPException:
                pass
        active_games.pop(self.channel.id, None)

    @discord.ui.button(label="Join", emoji="✋", style=discord.ButtonStyle.success)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id in {m.id for m in self.joined}:
            return await interaction.response.send_message("You're already in this lobby!", ephemeral=True)
        if len(self.joined) >= LOBBY_SIZE:
            return await interaction.response.send_message("This lobby is already full.", ephemeral=True)

        self.joined.append(interaction.user)

        if len(self.joined) >= LOBBY_SIZE:
            for child in self.children:
                child.disabled = True
            await interaction.response.edit_message(embed=self.embed(), view=self)
            await self.cog.launch_game(self.channel, self.host, self.joined)
            self.stop()
        else:
            await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Leave", emoji="🚪", style=discord.ButtonStyle.secondary)
    async def leave(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id == self.host.id:
            return await interaction.response.send_message(
                "You're the host — use **Cancel** instead if you want to close the lobby.", ephemeral=True
            )
        if interaction.user.id not in {m.id for m in self.joined}:
            return await interaction.response.send_message("You're not in this lobby.", ephemeral=True)

        self.joined = [m for m in self.joined if m.id != interaction.user.id]
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Cancel", emoji="✖️", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.host.id:
            return await interaction.response.send_message("Only the host can cancel this lobby.", ephemeral=True)
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            embed=make_embed("🕵️ Word Imposter — Cancelled", f"{self.host.mention} cancelled the lobby.", COLOR_WARN),
            view=self,
        )
        active_games.pop(self.channel.id, None)
        self.stop()


# ============================================================
# HINT MODAL — the player whose turn it is types their one-line hint.
# ============================================================

class HintModal(discord.ui.Modal):
    def __init__(self, cog: "WordImposter", game: WordImposterGame, player: Player):
        super().__init__(title="Submit your hint")
        self.cog = cog
        self.game = game
        self.player = player
        self.hint_input = discord.ui.TextInput(
            label="Your one-word/short hint",
            placeholder="Something that relates to the secret word…",
            max_length=100,
            required=True,
        )
        self.add_item(self.hint_input)

    async def on_submit(self, interaction: discord.Interaction):
        self.player.hint = self.hint_input.value.strip()
        await interaction.response.send_message("✅ Hint submitted!", ephemeral=True)
        await self.cog.after_hint_submitted(self.game, self.player)


class HintTurnView(discord.ui.View):
    """Posted in-channel for whoever's turn it currently is. Only that
    player can press the button (interaction_check), which is what
    actually enforces turn order - anyone else clicking it is rejected."""

    def __init__(self, cog: "WordImposter", game: WordImposterGame, player: Player):
        super().__init__(timeout=HINT_TIMEOUT_SECONDS)
        self.cog = cog
        self.game = game
        self.player = player

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.player.member.id:
            await interaction.response.send_message("It's not your turn to hint yet.", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        if self.player.hint is None and active_games.get(self.game.channel.id) is self.game:
            self.player.hint = "*(no hint given — ran out of time)*"
            for child in self.children:
                child.disabled = True
            await self.cog.after_hint_submitted(self.game, self.player, timed_out=True)

    @discord.ui.button(label="Give Hint", emoji="💡", style=discord.ButtonStyle.primary)
    async def give_hint(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(HintModal(self.cog, self.game, self.player))
        button.disabled = True
        try:
            await interaction.message.edit(view=self)
        except discord.HTTPException:
            pass
        self.stop()


# ============================================================
# VOTING VIEW — every alive player votes for who they think the
# Imposter is, via buttons (one per alive player, self-vote excluded).
# ============================================================

class VoteView(discord.ui.View):
    def __init__(self, cog: "WordImposter", game: WordImposterGame):
        super().__init__(timeout=VOTE_TIMEOUT_SECONDS)
        self.cog = cog
        self.game = game
        self.voters_done: set[int] = set()

        for target in game.alive_players():
            self.add_item(self._make_vote_button(target))

    def _make_vote_button(self, target: Player):
        button = discord.ui.Button(label=target.member.display_name, style=discord.ButtonStyle.secondary)

        async def callback(interaction: discord.Interaction):
            voter = self.game.get_player(interaction.user.id)
            if voter is None or not voter.alive:
                return await interaction.response.send_message("You're not an active player in this game.", ephemeral=True)
            if interaction.user.id in self.voters_done:
                return await interaction.response.send_message("You've already voted this round.", ephemeral=True)
            if interaction.user.id == target.member.id:
                return await interaction.response.send_message("You can't vote for yourself.", ephemeral=True)

            self.game.votes[interaction.user.id] = target.member.id
            self.voters_done.add(interaction.user.id)
            await interaction.response.send_message(f"🗳️ You voted for **{target.member.display_name}**.", ephemeral=True)

            if len(self.voters_done) >= len(self.game.alive_players()):
                for child in self.children:
                    child.disabled = True
                try:
                    await interaction.message.edit(view=self)
                except discord.HTTPException:
                    pass
                await self.cog.resolve_votes(self.game)

        button.callback = callback
        return button

    async def on_timeout(self):
        if active_games.get(self.game.channel.id) is not self.game:
            return
        for child in self.children:
            child.disabled = True
        try:
            await self.game.channel.send(
                embed=make_embed("⏰ Voting Time's Up", "Not everyone voted in time — tallying the votes cast so far.", COLOR_WARN)
            )
        except discord.HTTPException:
            pass
        await self.cog.resolve_votes(self.game)


# ============================================================
# IMPOSTER'S FINAL GUESS MODAL
# ============================================================

class FinalGuessModal(discord.ui.Modal):
    def __init__(self, cog: "WordImposter", game: WordImposterGame, imposter_player: Player):
        super().__init__(title="Guess the secret word!")
        self.cog = cog
        self.game = game
        self.imposter_player = imposter_player
        self.guess_input = discord.ui.TextInput(
            label="What's the secret word?",
            placeholder="Type your guess…",
            max_length=100,
            required=True,
        )
        self.add_item(self.guess_input)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.send_message("Guess locked in!", ephemeral=True)
        await self.cog.resolve_final_guess(self.game, self.guess_input.value.strip())


class FinalGuessView(discord.ui.View):
    def __init__(self, cog: "WordImposter", game: WordImposterGame, imposter_player: Player):
        super().__init__(timeout=60)
        self.cog = cog
        self.game = game
        self.imposter_player = imposter_player

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.imposter_player.member.id:
            await interaction.response.send_message("Only the caught Imposter can guess.", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        if active_games.get(self.game.channel.id) is self.game:
            await self.cog.resolve_final_guess(self.game, None)

    @discord.ui.button(label="Guess the Word", emoji="🎯", style=discord.ButtonStyle.danger)
    async def guess(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(FinalGuessModal(self.cog, self.game, self.imposter_player))
        self.stop()


# ============================================================
# COG
# ============================================================

class WordImposter(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    # -------- launching a game from a full lobby --------

    async def launch_game(self, channel: discord.abc.Messageable, host: discord.Member, members: list[discord.Member]):
        guild_id = channel.guild.id
        category, word = pick_category_and_word(guild_id)
        game = WordImposterGame(self.bot, channel, host, category, word)
        game.players = [Player(m) for m in members]
        game.assign_roles()
        active_games[channel.id] = game

        failed_dms = []
        for p in game.players:
            if p.role == "imposter":
                embed = make_embed(
                    "🕵️ You are the IMPOSTER!",
                    (
                        f"Category: **{category}**\n\n"
                        "You do **not** know the secret word. Listen to the other players' hints, "
                        "blend in, and try to guess it or avoid getting voted out.\n\n"
                        "Give vague hints that could apply to lots of words in this category — "
                        "don't let the Innocents catch on!"
                    ),
                    COLOR_BAD,
                )
            else:
                embed = make_embed(
                    "✅ You are INNOCENT",
                    (
                        f"Category: **{category}**\n"
                        f"Secret word: **{word}**\n\n"
                        "Give hints about the word without saying it outright — vague enough to not "
                        "help the Imposter, but clear enough that the other Innocent knows you know it. "
                        "One player among you doesn't know the word — figure out who!"
                    ),
                    COLOR_GOOD,
                )
            ok = await _try_dm(p.member, embed)
            if not ok:
                failed_dms.append(p.member)

        if failed_dms:
            names = ", ".join(m.mention for m in failed_dms)
            await channel.send(
                embed=make_embed(
                    "⚠️ Couldn't DM everyone",
                    f"I couldn't send a DM to: {names}\nThey need to enable DMs from server members and the game will be cancelled.",
                    COLOR_WARN,
                )
            )
            active_games.pop(channel.id, None)
            return

        await channel.send(
            embed=make_embed(
                "🎮 Game Started!",
                (
                    f"Category: **{category}** (the word itself was only DMed to Innocents)\n\n"
                    f"Players: {', '.join(m.mention for m in members)}\n\n"
                    "Everyone's role has been sent via DM. Starting the hint round…"
                ),
            )
        )
        await self.begin_hint_round(game)

    # -------- hint phase --------

    async def begin_hint_round(self, game: WordImposterGame):
        game.start_hint_round()
        await game.channel.send(
            embed=make_embed(
                f"💡 Round {game.round_number} — Hints",
                (
                    f"Category: **{game.category}**\n\n"
                    "Each remaining player gives one hint, in the order below:\n"
                    + "\n".join(f"{i + 1}. {p.member.mention}" for i, p in enumerate(game._turn_order))
                ),
            )
        )
        await self.prompt_next_hint(game)

    async def prompt_next_hint(self, game: WordImposterGame):
        player = game.current_turn_player()
        if player is None:
            return  # shouldn't happen; all_hints_submitted gate covers completion
        await game.channel.send(
            content=player.member.mention,
            embed=make_embed("💡 Your turn to hint!", f"{player.member.mention}, click below to submit your hint."),
            view=HintTurnView(self, game, player),
        )

    async def after_hint_submitted(self, game: WordImposterGame, player: Player, timed_out: bool = False):
        if active_games.get(game.channel.id) is not game:
            return
        await game.channel.send(
            embed=make_embed(
                f"💬 {player.member.display_name}'s hint",
                f"**{player.hint}**",
                COLOR_WARN if timed_out else COLOR,
            )
        )
        game.advance_turn()

        if game.all_hints_submitted():
            await self.begin_voting(game)
        else:
            await self.prompt_next_hint(game)

    # -------- voting phase --------

    async def begin_voting(self, game: WordImposterGame):
        game.phase = "voting"
        await game.channel.send(
            embed=make_embed(
                "🗳️ Voting Time",
                "All hints are in! Vote for who you think the **Imposter** is.\n"
                f"Players still in the game: {', '.join(p.member.mention for p in game.alive_players())}",
                COLOR_WARN,
            ),
            view=VoteView(self, game),
        )

    async def resolve_votes(self, game: WordImposterGame):
        if active_games.get(game.channel.id) is not game:
            return

        tally: dict[int, int] = {}
        for target_id in game.votes.values():
            tally[target_id] = tally.get(target_id, 0) + 1

        if not tally:
            await game.channel.send(embed=make_embed("🗳️ No Votes Cast", "Nobody voted — moving straight to another hint round.", COLOR_WARN))
            return await self.begin_hint_round(game)

        top_votes = max(tally.values())
        top_targets = [uid for uid, count in tally.items() if count == top_votes]

        if len(top_targets) > 1:
            names = ", ".join(game.get_player(uid).member.display_name for uid in top_targets)
            await game.channel.send(
                embed=make_embed("🤝 It's a Tie", f"Tied between: **{names}**. Nobody is eliminated — another hint round begins.", COLOR_WARN)
            )
            return await self.begin_hint_round(game)

        eliminated_id = top_targets[0]
        eliminated = game.get_player(eliminated_id)
        eliminated.alive = False

        if eliminated.role == "imposter":
            await game.channel.send(
                embed=make_embed(
                    "🎯 Caught the Imposter!",
                    f"**{eliminated.member.display_name}** was voted out and they WERE the Imposter!\n\n"
                    "They get one last chance to steal the win by guessing the secret word…",
                    COLOR_GOOD,
                )
            )
            await game.channel.send(
                content=eliminated.member.mention,
                embed=make_embed("🎯 Final Guess", "You were caught! Guess the secret word to still win."),
                view=FinalGuessView(self, game, eliminated),
            )
            return

        # Wrongly eliminated an Innocent — per spec, do NOT end the game.
        await game.channel.send(
            embed=make_embed(
                "❌ Wrong Guess",
                f"**{eliminated.member.display_name}** was voted out, but they were **Innocent**!\n\n"
                "The game continues with the remaining players…",
                COLOR_BAD,
            )
        )

        remaining = game.alive_players()
        imposter_still_in = any(p.role == "imposter" for p in remaining)

        if not imposter_still_in:
            # Shouldn't be reachable (the Imposter is only removed via a
            # correct vote, handled above), but guard it as a natural end
            # rather than ever leaving a game stuck with no Imposter left.
            return await self.end_game(game, imposter_won=False, reason="The Imposter is no longer in the game.")

        if len(remaining) <= 1:
            # Natural ending: can't hint or vote with one player left.
            imp = game.imposter()
            return await self.end_game(
                game, imposter_won=True,
                reason=f"Only one player remains and the Imposter ({imp.member.display_name}) was never caught."
            )

        game.round_number += 1
        await self.begin_hint_round(game)

    # -------- final guess & game end --------

    async def resolve_final_guess(self, game: WordImposterGame, guess: str | None):
        if active_games.get(game.channel.id) is not game:
            return

        if guess is None:
            return await self.end_game(game, imposter_won=False, reason="The caught Imposter didn't guess in time.")

        correct = guess.strip().lower() == game.word.strip().lower()
        if correct:
            await self.end_game(game, imposter_won=True, reason=f"They guessed **{guess}** — correct!")
        else:
            await self.end_game(game, imposter_won=False, reason=f"They guessed **{guess}** — the word was **{game.word}**.")

    async def end_game(self, game: WordImposterGame, imposter_won: bool, reason: str):
        imp = game.imposter()
        innocents = [p for p in game.players if p.role == "innocent"]

        if imposter_won:
            title = "🕵️ The Imposter Wins!"
            color = COLOR_BAD
        else:
            title = "🛡️ The Innocents Win!"
            color = COLOR_GOOD

        await game.channel.send(
            embed=make_embed(
                title,
                (
                    f"{reason}\n\n"
                    f"**Secret word:** {game.word} ({game.category})\n"
                    f"**Imposter:** {imp.member.mention}\n"
                    f"**Innocents:** {', '.join(p.member.mention for p in innocents)}"
                ),
                color,
            )
        )
        active_games.pop(game.channel.id, None)

    # -------- slash command entry point --------

    @app_commands.command(name="wordimposter", description="Start a game of Word Imposter (3 players).")
    @app_commands.guild_only()
    async def wordimposter(self, interaction: discord.Interaction):
        if interaction.channel_id in active_games:
            return await interaction.response.send_message("A game is already running in this channel.", ephemeral=True)

        lobby = LobbyView(self, interaction.user, interaction.channel)
        await interaction.response.send_message(embed=lobby.embed(), view=lobby)
        lobby.message = await interaction.original_response()


async def setup(bot):
    await bot.add_cog(WordImposter(bot))
