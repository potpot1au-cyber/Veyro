
import os
import re
import json
import sqlite3
import asyncio
import logging

from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands, tasks
from discord import app_commands


# =========================================================
# CONFIGURATION
# =========================================================

GIF_URL = "https://media.giphy.com/media/lT4Ix992z2zfO/giphy.gif"

MUTE_DURATION_SECONDS = 60
COUNTDOWN_SECONDS = 1

# How many consecutive times countdown_and_delete() may fail for the same
# (guild, member) before the stuck record is cleared instead of being
# retried again on the next 5-second restore_checker tick. Without this cap,
# a single countdown that hits any persistent error (a 429 included) retried
# forever, every 5 seconds, which could itself prolong a global rate limit.
MAX_FINISHING_ATTEMPTS = 6

DB_PATH = os.getenv(
    "NUKE_ROLES_DB",
    os.path.join(os.path.dirname(__file__), "nuke_roles.sqlite3")
)

logger = logging.getLogger("discord.nuke")


# =========================================================
# DATABASE
# =========================================================

def database_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():
    with database_connection() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS active_nukes (
                guild_id INTEGER NOT NULL,
                member_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                role_ids TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                PRIMARY KEY (guild_id, member_id)
            )
        """)
        db.commit()


def save_nuke(guild_id, member_id, channel_id, message_id, role_ids):
    with database_connection() as db:
        db.execute("""
            INSERT OR REPLACE INTO active_nukes
            (guild_id, member_id, channel_id, message_id, role_ids, status)
            VALUES (?, ?, ?, ?, ?, 'active')
        """, (
            guild_id,
            member_id,
            channel_id,
            message_id,
            json.dumps(role_ids)
        ))
        db.commit()


def get_nukes():
    with database_connection() as db:
        return db.execute(
            "SELECT * FROM active_nukes"
        ).fetchall()


def get_nuke(guild_id, member_id):
    with database_connection() as db:
        return db.execute("""
            SELECT * FROM active_nukes
            WHERE guild_id = ? AND member_id = ?
        """, (guild_id, member_id)).fetchone()


def set_finishing(guild_id, member_id):
    with database_connection() as db:
        cursor = db.execute("""
            UPDATE active_nukes
            SET status = 'finishing'
            WHERE guild_id = ?
            AND member_id = ?
            AND status = 'active'
        """, (guild_id, member_id))
        db.commit()
        return cursor.rowcount > 0


def delete_nuke(guild_id, member_id):
    with database_connection() as db:
        db.execute("""
            DELETE FROM active_nukes
            WHERE guild_id = ? AND member_id = ?
        """, (guild_id, member_id))
        db.commit()


# =========================================================
# NUKE COG
# =========================================================

class NukeCommand(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        self.finishing = set()
        # Per-(guild, member) count of consecutive failed countdown_and_delete
        # attempts - see MAX_FINISHING_ATTEMPTS / countdown_and_delete.
        self.finishing_attempts = {}
        initialize_database()
        self.restore_checker.start()

    def cog_unload(self):
        self.restore_checker.cancel()

    # -----------------------------------------------------
    # PERMISSIONS
    # -----------------------------------------------------

    async def is_authorized(self, author):
        if await self.bot.is_owner(author):
            return True

        if author.guild_permissions.administrator:
            return True

        if author.id == author.guild.owner_id:
            return True

        return False

    async def validate_target(self, guild, author, target):

        if target.id == guild.owner_id:
            return "You cannot target the server owner."

        if target.bot:
            return "You cannot target bots."

        if target.id == author.id:
            return "You cannot target yourself."

        if not await self.is_authorized(author):
            return "You need administrator permissions or bot ownership."

        bot_member = guild.me

        if bot_member is None:
            return "I could not find my server member."

        if not bot_member.guild_permissions.moderate_members:
            return "I need the Moderate Members permission."

        if not bot_member.guild_permissions.manage_roles:
            return "I need the Manage Roles permission."

        if target.top_role >= bot_member.top_role:
            return "My highest role must be above the target's highest role."

        existing = get_nuke(guild.id, target.id)

        if existing:
            return "This member already has an active Nuke mute."

        return None

    # -----------------------------------------------------
    # ROLE MANAGEMENT
    # -----------------------------------------------------

    def get_removable_roles(self, member):

        bot_member = member.guild.me

        return [
            role for role in member.roles
            if role != member.guild.default_role
            and not role.managed
            and role < bot_member.top_role
        ]

    async def remove_member_roles(self, member):

        roles = self.get_removable_roles(member)

        role_ids = [role.id for role in roles]

        if roles:
            await member.remove_roles(
                *roles,
                reason="Nuke mute"
            )

        return role_ids

    async def restore_member_roles(self, guild, member_id, role_ids):

        try:
            member = guild.get_member(member_id)

            if member is None:
                member = await guild.fetch_member(member_id)

            bot_member = guild.me

            roles_to_restore = []

            for role_id in role_ids:
                role = guild.get_role(int(role_id))

                if role is None:
                    continue

                if role.managed:
                    continue

                if role >= bot_member.top_role:
                    continue

                if role not in member.roles:
                    roles_to_restore.append(role)

            if roles_to_restore:
                await member.add_roles(
                    *roles_to_restore,
                    reason="Nuke mute expired - restoring roles"
                )

            return True

        except discord.NotFound:
            logger.warning(
                "Could not restore roles: member %s left the server.",
                member_id
            )
            return False

        except discord.Forbidden:
            logger.exception("Missing permissions while restoring roles.")
            return False

        except Exception:
            logger.exception("Role restoration failed.")
            return False

    # -----------------------------------------------------
    # ANNOUNCEMENT
    # -----------------------------------------------------

    def create_embed(self, member, description):

        embed = discord.Embed(
            title="☢️ NUKE ACTIVATED",
            description=description,
            color=discord.Color.dark_red(),
            timestamp=datetime.now(timezone.utc)
        )

        embed.set_image(url=GIF_URL)
        embed.set_footer(text="Vexor Security System")

        return embed

    async def send_announcement(self, channel, member):

        embed = self.create_embed(
            member,
            f"{member.mention} has been muted by the Nuke system.\n\n"
            f"The announcement will remain until the mute ends."
        )

        return await channel.send(
            content=f"☢️ **NUKE — {member}**",
            embed=embed,
            allowed_mentions=discord.AllowedMentions(users=True)
        )

    # -----------------------------------------------------
    # EXECUTE NUKE
    # -----------------------------------------------------

    async def execute_nuke(self, guild, channel, author, target):

        error = await self.validate_target(
            guild,
            author,
            target
        )

        if error:
            return False, error

        announcement = None
        role_ids = []

        try:
            announcement = await self.send_announcement(
                channel,
                target
            )

            # Apply native Discord timeout.
            await target.timeout(
                timedelta(seconds=MUTE_DURATION_SECONDS),
                reason=f"Nuke mute by {author}"
            )

            # Remove roles after timeout succeeds.
            role_ids = await self.remove_member_roles(target)

            # Persist everything needed for restoration.
            save_nuke(
                guild.id,
                target.id,
                channel.id,
                announcement.id,
                role_ids
            )

            return True, "Nuke mute activated successfully."

        except discord.Forbidden:
            logger.exception("Nuke failed due to missing permissions.")

            if role_ids:
                await self.restore_member_roles(
                    guild,
                    target.id,
                    role_ids
                )

            try:
                await target.timeout(
                    None,
                    reason="Rolling back failed Nuke operation"
                )
            except Exception:
                pass

            if announcement:
                try:
                    await announcement.delete()
                except Exception:
                    pass

            return False, "I do not have enough permissions to complete this."

        except Exception as error:
            logger.exception("Nuke execution failed.")

            if role_ids:
                await self.restore_member_roles(
                    guild,
                    target.id,
                    role_ids
                )

            try:
                await target.timeout(
                    None,
                    reason="Rolling back failed Nuke operation"
                )
            except Exception:
                pass

            if announcement:
                try:
                    await announcement.delete()
                except Exception:
                    pass

            return False, f"Nuke failed: {error}"

    # -----------------------------------------------------
    # COUNTDOWN AND CLEANUP
    # -----------------------------------------------------

    async def countdown_and_delete(self, row):

        guild_id = row["guild_id"]
        member_id = row["member_id"]

        key = (guild_id, member_id)

        if key in self.finishing:
            return

        # Any unhandled failure below used to fall through to the bare
        # `except Exception: logger.exception(...)` at the bottom without
        # ever calling delete_nuke(). Since the row's status stays
        # 'finishing', restore_checker's 5-second loop called this function
        # again, and again, forever - including re-sending the exact
        # Discord API calls that may have failed in the first place (e.g.
        # during a 429). That turned one bad countdown into a permanent
        # every-5-seconds drip against the API. This cap gives up and
        # cleans up the row after a few tries instead.
        attempts = self.finishing_attempts.get(key, 0) + 1
        self.finishing_attempts[key] = attempts

        if attempts > MAX_FINISHING_ATTEMPTS:
            logger.error(
                "Nuke countdown for member %s in guild %s failed %s times in a "
                "row; giving up and clearing the record so it stops retrying.",
                member_id, guild_id, attempts - 1,
            )
            delete_nuke(guild_id, member_id)
            self.finishing_attempts.pop(key, None)
            return

        self.finishing.add(key)

        try:
            guild = self.bot.get_guild(guild_id)

            if guild is None:
                return

            role_ids = json.loads(row["role_ids"])

            # Restore the saved roles first.
            await self.restore_member_roles(
                guild,
                member_id,
                role_ids
            )

            channel = guild.get_channel(row["channel_id"])

            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(
                        row["channel_id"]
                    )
                except Exception:
                    delete_nuke(guild_id, member_id)
                    self.finishing_attempts.pop(key, None)
                    return

            try:
                message = await channel.fetch_message(
                    row["message_id"]
                )
            except discord.NotFound:
                delete_nuke(guild_id, member_id)
                self.finishing_attempts.pop(key, None)
                return
            except Exception:
                logger.exception("Could not fetch Nuke announcement.")
                return

            # Countdown begins ONLY after the mute is gone.
            for number in (3, 2, 1):

                embed = discord.Embed(
                    title="☢️ NUKE COMPLETE",
                    description=(
                        f"The mute has ended.\n\n"
                        f"Announcement disappearing in **{number}...**"
                    ),
                    color=discord.Color.orange()
                )

                embed.set_image(url=GIF_URL)
                embed.set_footer(text="Vexor Security System")

                try:
                    await message.edit(embed=embed)
                except discord.NotFound:
                    break

                await asyncio.sleep(COUNTDOWN_SECONDS)

            try:
                await message.delete()
            except discord.NotFound:
                pass
            except discord.Forbidden:
                logger.exception(
                    "Missing permission to delete Nuke announcement."
                )
                return

            delete_nuke(guild_id, member_id)
            self.finishing_attempts.pop(key, None)

        except Exception:
            # Left to retry on the next 5-second tick, up to
            # MAX_FINISHING_ATTEMPTS above - not retried immediately, so a
            # 429 here gets Discord's own global cooldown rather than
            # another request right away.
            logger.exception("Nuke countdown failed (attempt %s).", attempts)

        finally:
            self.finishing.discard(key)

    # -----------------------------------------------------
    # CHECK TIMEOUT STATUS
    # -----------------------------------------------------

    async def check_record(self, row):

        guild_id = row["guild_id"]
        member_id = row["member_id"]

        if row["status"] == "finishing":
            await self.countdown_and_delete(row)
            return

        guild = self.bot.get_guild(guild_id)

        if guild is None:
            return

        try:
            member = guild.get_member(member_id)

            if member is None:
                member = await guild.fetch_member(member_id)

            timeout_until = member.timed_out_until

            if timeout_until is None:
                # The timeout was manually removed or expired.
                if set_finishing(guild_id, member_id):
                    updated_row = get_nuke(guild_id, member_id)

                    if updated_row:
                        await self.countdown_and_delete(updated_row)

                return

            if timeout_until <= datetime.now(timezone.utc):
                if set_finishing(guild_id, member_id):
                    updated_row = get_nuke(guild_id, member_id)

                    if updated_row:
                        await self.countdown_and_delete(updated_row)

        except discord.NotFound:
            logger.warning(
                "Member %s no longer exists in guild %s.",
                member_id,
                guild_id
            )

        except Exception:
            logger.exception("Failed to check Nuke timeout.")

    # -----------------------------------------------------
    # PERIODIC BACKUP CHECKER
    # -----------------------------------------------------

    @tasks.loop(seconds=5)
    async def restore_checker(self):

        for row in get_nukes():
            await self.check_record(row)

    @restore_checker.before_loop
    async def before_restore_checker(self):
        await self.bot.wait_until_ready()

    # -----------------------------------------------------
    # IMMEDIATE DETECTION WHEN MANUALLY UNMUTED
    # -----------------------------------------------------

    @commands.Cog.listener()
    async def on_member_update(self, before, after):

        old_timeout = before.timed_out_until
        new_timeout = after.timed_out_until

        if old_timeout is not None and new_timeout is None:

            row = get_nuke(
                after.guild.id,
                after.id
            )

            if row and set_finishing(
                after.guild.id,
                after.id
            ):
                updated_row = get_nuke(
                    after.guild.id,
                    after.id
                )

                if updated_row:
                    await self.countdown_and_delete(updated_row)

    # -----------------------------------------------------
    # TEXT COMMANDS
    # .nuke @user
    # nuke @user
    # -----------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message):

        if message.author.bot:
            return

        if message.guild is None:
            return

        pattern = (
            r"^(?:\.nuke|nuke)\s+"
            r"(<@!?\d{15,20}>|\d{15,20})\s*$"
        )

        match = re.match(
            pattern,
            message.content.strip(),
            re.IGNORECASE
        )

        if not match:
            return

        if not await self.is_authorized(message.author):
            return

        raw_target = match.group(1)

        target_id_match = re.search(
            r"\d{15,20}",
            raw_target
        )

        if not target_id_match:
            return

        target_id = int(target_id_match.group())

        target = message.guild.get_member(target_id)

        if target is None:
            try:
                target = await message.guild.fetch_member(target_id)
            except discord.NotFound:
                await message.channel.send(
                    "That member could not be found."
                )
                return
            except Exception:
                await message.channel.send(
                    "I could not fetch that member."
                )
                return

        success, result = await self.execute_nuke(
            message.guild,
            message.channel,
            message.author,
            target
        )

        if success:
            await message.channel.send(
                f"☢️ Nuke mute activated for {target.mention}."
            )
        else:
            await message.channel.send(result)

    # -----------------------------------------------------
    # SLASH COMMAND
    # /nuke user:@member
    # -----------------------------------------------------

    @app_commands.command(
        name="nuke",
        description="Activate the Nuke mute system on a member."
    )
    @app_commands.describe(user="The member to target")
    @app_commands.guild_only()
    async def nuke_slash(
        self,
        interaction: discord.Interaction,
        user: discord.Member
    ):

        await interaction.response.defer(
            ephemeral=True
        )

        success, result = await self.execute_nuke(
            interaction.guild,
            interaction.channel,
            interaction.user,
            user
        )

        if success:
            await interaction.followup.send(
                f"☢️ Nuke mute activated for {user.mention}.",
                ephemeral=True
            )
        else:
            await interaction.followup.send(
                result,
                ephemeral=True
            )


# =========================================================
# EXTENSION SETUP
# =========================================================

async def setup(bot):
    await bot.add_cog(NukeCommand(bot))
