"""
Vexor web dashboard.

Runs inside the bot's own asyncio event loop (aiohttp), bound to 0.0.0.0:$PORT.
Every setting is read from / written to the bot's real storage:

  * main.py  -> `config` table through ctx["get_config"] / ctx["set_config"]
  * leveling -> the live `commands.leveling` module (same SQLite tables, same
                helper functions and cog methods the slash commands use)
  * backups  -> ctx["perform_backup"] (the same function /backup_now uses)

Secrets are only read from environment variables and are never sent to the browser.
"""

import os
import re
import math
import base64
import time
import asyncio
import hmac
import json
import secrets
import hashlib
import html
import logging
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode, urlparse

import aiohttp
import discord
from aiohttp import web
from discord import app_commands

try:
    import psutil
except ImportError:  # pragma: no cover - optional dependency
    psutil = None

from . import security_dashboard as secdash

log = logging.getLogger("Vexor.Dashboard")

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = ("index.html", "style.css", "app.js")
DISCORD_API = "https://discord.com/api/v10"
SESSION_COOKIE = "vexor_session"
STATE_COOKIE = "vexor_oauth_state"
SESSION_TTL = 7 * 24 * 3600
API_PREFIX = "/dashboard/api"

ADMINISTRATOR = 0x8
STAFF_ROLES_KEY = "dash_staff_roles"          # per-guild config: comma separated role ids
STAFF_MANAGE_KEY = "dash_staff_manage_guild"  # per-guild config: "true" lets Manage Server holders in

# Rank hierarchy used by the dashboard's 4-tier permission system. Higher index = more access.
# "owner"       -> the real bot owner (discord.py bot.is_owner / team member). Set only by Discord
#                  application ownership - never configurable from the dashboard.
# "guild_owner" -> the real Discord guild owner (guild.owner_id), automatically granted the
#                  guild-owner-exclusive sections for their own server - no bot-owner action needed.
# "admin"       -> holds the Discord Administrator permission in this guild.
# "staff"       -> a configured dashboard-staff role or (if enabled) Manage Server.
RANK_ORDER = {"staff": 0, "admin": 1, "guild_owner": 2, "owner": 3}

# Per-guild sections that are guild-owner-exclusive: reachable only by the real Discord guild
# owner of that specific server (guild.owner_id), resolved fresh from Discord on every request -
# never by whitelist, never cross-server - or by the real bot owner (bot.is_owner), who gets the
# same access to these sections for every server as a convenience, checked fresh every request
# (see guild_for()). The bot owner also has the separate Owner Only section for their own infra
# pages, which is unrelated to this.
GUILD_OWNER_SECTIONS = {"access", "backups", "honeypot", "quarantine-dashboard"}

# Sections a "staff" dashboard rank may reach. Everything else in a guild's settings is
# invisible and unreachable to staff, both in the UI and on every API route.
STAFF_ALLOWED_SECTIONS = {"ai-chat"}

# Fixed descriptions of what each logging category records (taken from main.py's event handlers).
LOG_DESCRIPTIONS = {
    "moderation": "Ban, kick, timeout, warn and purge actions.",
    "messages": "Deleted and edited messages.",
    "members": "Members joining and leaving.",
    "roles": "Roles created, deleted and updated.",
    "channels": "Channels created, deleted and updated.",
    "security": "Anti-spam / mention-spam violations and automatic timeouts.",
    "backups": "Backup uploads. This channel is also where backup files are sent.",
}

# Category for each command defined directly in main.py (extensions use their cog name).
CORE_CATEGORIES = {
    "ban": "Moderation", "kick": "Moderation", "timeout": "Moderation",
    "untimeout": "Moderation", "purge": "Moderation", "warn": "Moderation",
    "warnings": "Moderation",
    "role_create": "Server Management", "role_add": "Server Management",
    "role_remove": "Server Management", "channel_create": "Server Management",
    "category_create": "Server Management", "serverinfo": "Server Management",
    "backup_now": "Backups", "backup_interval": "Backups", "backup_status": "Backups",
    "security_config": "Security",
    "help": "General", "ping": "General", "vexor": "General",
}

MODULE_CATEGORIES = {
    "leveling": "Leveling", "quarantine": "Security", "nuke": "Fun", "uwu": "Fun",
    "truth_or_dare": "Fun", "data_centre": "Data Centre (owner only)", "tickets": "Tickets",
    "grantrole": "Roles", "afk": "AFK", "messages": "Messages",
    "address": "Utility", "hello": "General", "reaction_roles": "Reaction Roles",
    "muchupdates": "MuchUpdate (owner only)", "ai_chat": "AI Chatbot", "economy": "Economy",
    "verify": "Verification",
}

# Extensions whose commands are ENTIRELY owner-only (every command inside
# them already enforces this server-side via bot.is_owner / require_owner).
# Used only to group them under the Owner Only dashboard category below -
# it does not change their real permission checks, which live in the cogs
# themselves. Commands that mix owner + regular access (grantrole, nuke)
# are intentionally NOT listed here, so they stay visible where they
# already are for the members who are allowed to use them.
OWNER_ONLY_MODULES = {"data_centre", "muchupdates"}
BOOT_TIME = time.time()
_PROCESS = psutil.Process(os.getpid()) if psutil else None

# Which dashboard page configures a command (only commands that really have settings).
CONFIG_PAGES = {
    "backup_now": "backups", "backup_interval": "backups", "backup_status": "backups",
    "security_config": "automod",
    "warn": "moderation", "warnings": "moderation",
    "ai": "ai-chat",
}


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ------------------------------------------------------------------
# small validators
# ------------------------------------------------------------------

def v_bool(value, label):
    if isinstance(value, bool):
        return value
    raise ApiError(400, f"{label} must be true or false.")


def v_int(value, low, high, label):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ApiError(400, f"{label} must be a number.")
    try:
        number = int(value)
    except ValueError:
        raise ApiError(400, f"{label} must be a number.")
    if not low <= number <= high:
        raise ApiError(400, f"{label} must be between {low} and {high}.")
    return number


def v_snowflake(value, label):
    return v_int(value, 1, 2 ** 63 - 1, label)


MAX_AVATAR_BYTES = 8 * 1024 * 1024
_AVATAR_MIME_TYPES = ("image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp")


def v_image_data_url(value, label="Image"):
    """Decodes a data: URL (as produced by FileReader.readAsDataURL on the
    frontend) into raw image bytes, validating its type and size."""
    if not isinstance(value, str) or not value.startswith("data:image/"):
        raise ApiError(400, f"{label} must be a PNG, JPG, GIF or WEBP file.")
    header, _, b64data = value.partition(",")
    if not b64data or not any(t in header for t in _AVATAR_MIME_TYPES):
        raise ApiError(400, f"{label} must be a PNG, JPG, GIF or WEBP file.")
    try:
        data = base64.b64decode(b64data, validate=True)
    except Exception:
        raise ApiError(400, f"{label} could not be read - try a different file.")
    if not data:
        raise ApiError(400, f"{label} is empty.")
    if len(data) > MAX_AVATAR_BYTES:
        raise ApiError(400, f"{label} must be smaller than {MAX_AVATAR_BYTES // (1024 * 1024)} MB.")
    return data


def iso_now():
    return datetime.now(timezone.utc).isoformat()


class Dashboard:
    def __init__(self, bot, ctx):
        self.bot = bot
        self.ctx = ctx
        self.db = ctx["db"]
        self.get_config = ctx["get_config"]
        self.set_config = ctx["set_config"]
        self.get_number = ctx["get_number"]

        self.client_id = os.getenv("DISCORD_CLIENT_ID", "").strip()
        self.client_secret = os.getenv("DISCORD_CLIENT_SECRET", "").strip()
        self.redirect_uri = os.getenv("DISCORD_REDIRECT_URI", "").strip()
        self.session_secret = os.getenv("SESSION_SECRET", "").strip()

        self.missing = [
            name for name, value in (
                ("DISCORD_CLIENT_ID", self.client_id),
                ("DISCORD_CLIENT_SECRET", self.client_secret),
                ("DISCORD_REDIRECT_URI", self.redirect_uri),
                ("SESSION_SECRET", self.session_secret),
            ) if not value
        ]

        if not self.missing and len(self.session_secret) < 16:
            self.missing.append("SESSION_SECRET (use at least 16 random characters)")

        parsed = urlparse(self.redirect_uri)
        self.origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else ""
        self.secure_cookie = parsed.scheme == "https"

        self.sessions = {}   # in-memory cache; the SQLite table below is the source of truth

        self.db.execute("""
            CREATE TABLE IF NOT EXISTS dashboard_sessions (
                sid_hash TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                exp REAL NOT NULL
            )
        """)
        self.db.execute("DELETE FROM dashboard_sessions WHERE exp < ?", (time.time(),))
        self.db.commit()

        self.db.execute("""
            CREATE TABLE IF NOT EXISTS dashboard_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                user_name TEXT NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        self.db.commit()

        # Server Network: bump a counter whenever the bot joins/leaves/updates a server so the
        # owner page can refresh itself. Listeners are additive and don't touch existing handlers.
        self.network_rev = 0
        for event in ("on_guild_join", "on_guild_remove", "on_guild_update"):
            self.bot.add_listener(self._network_changed, event)

    async def _network_changed(self, *_args):
        self.network_rev += 1

    async def _session_cache_cleanup(self):
        """self.sessions only ever grew: a session is added on login or on first
        use after a restart, and only ever removed again if that exact session
        happens to get used again after expiring (session() calls _drop_session
        lazily). Someone who logs in once, or whose cookie just expires and they
        re-login, leaves their old entry - full guild list included - sitting in
        memory forever. This just sweeps out entries that are already expired;
        it never touches a session that's still valid, so nobody gets logged out
        early."""
        await self.bot.wait_until_ready()

        while not self.bot.is_closed():
            try:
                now = time.time()

                for sid, sess in list(self.sessions.items()):
                    if sess["exp"] < now:
                        self.sessions.pop(sid, None)

            except Exception:
                log.exception("Dashboard session cache cleanup failed.")

            await asyncio.sleep(3600)

    # ==============================================================
    # sessions / cookies
    # ==============================================================

    def _sign(self, value):
        mac = hmac.new(self.session_secret.encode(), value.encode(), hashlib.sha256)
        return f"{value}.{mac.hexdigest()}"

    def _unsign(self, signed):
        if not signed or "." not in signed:
            return None
        value, _, mac = signed.rpartition(".")
        good = hmac.new(self.session_secret.encode(), value.encode(), hashlib.sha256).hexdigest()
        return value if hmac.compare_digest(mac, good) else None

    @staticmethod
    def _sid_hash(sid):
        # Only a hash of the session id is stored, so a leaked database cannot be replayed as a cookie.
        return hashlib.sha256(sid.encode()).hexdigest()

    def _persist_session(self, sid, sess):
        data = json.dumps({"user": sess["user"], "guilds": sess["guilds"], "csrf": sess["csrf"]})
        self.db.execute(
            "INSERT OR REPLACE INTO dashboard_sessions (sid_hash, data, exp) VALUES (?, ?, ?)",
            (self._sid_hash(sid), data, sess["exp"]),
        )
        self.db.commit()

    def _drop_session(self, sid):
        self.sessions.pop(sid, None)
        self.db.execute("DELETE FROM dashboard_sessions WHERE sid_hash=?", (self._sid_hash(sid),))
        self.db.commit()

    def session(self, request):
        sid = self._unsign(request.cookies.get(SESSION_COOKIE))
        if not sid:
            return None
        sess = self.sessions.get(sid)
        if sess is None:  # not cached (e.g. the bot restarted) -> restore from SQLite
            row = self.db.execute(
                "SELECT data, exp FROM dashboard_sessions WHERE sid_hash=?", (self._sid_hash(sid),)).fetchone()
            if not row:
                return None
            try:
                sess = json.loads(row["data"])
                sess["exp"] = float(row["exp"])
                sess["hits"] = []
                sess["user"]["id"] = int(sess["user"]["id"])
            except (ValueError, KeyError, TypeError):
                self._drop_session(sid)
                return None
            self.sessions[sid] = sess
        if sess["exp"] < time.time():
            self._drop_session(sid)
            return None
        return sess

    def _set_cookie(self, response, name, value, max_age):
        response.set_cookie(
            name, value, max_age=max_age, httponly=True,
            secure=self.secure_cookie, samesite="Lax", path="/",
        )

    # ==============================================================
    # permissions
    # ==============================================================

    async def _member(self, guild, user_id):
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.HTTPException:
                return None
        return member

    def staff_config(self, guild):
        """(set of staff role ids that still exist, whether Manage Server holders are allowed)."""
        raw = self.get_config(guild.id, STAFF_ROLES_KEY, "") or ""
        ids = {int(x) for x in raw.split(",") if x.strip().isdigit()}
        ids &= {r.id for r in guild.roles}
        return ids, self.get_config(guild.id, STAFF_MANAGE_KEY, "false") == "true"

    def has_staff_config(self, guild):
        ids, manage = self.staff_config(guild)
        return bool(ids) or manage

    async def access_level(self, guild, user_id):
        """'guild_owner' (the real Discord guild owner), 'admin' (Administrator permission),
        'staff' (configured role or Manage Server), or None. Checked live against Discord data
        every time - never trusted from the frontend or cached from login."""
        if guild.owner_id == user_id:
            return "guild_owner"
        member = await self._member(guild, user_id)
        if member is None:
            return None
        perms = member.guild_permissions
        if perms.administrator:
            return "admin"
        ids, manage = self.staff_config(guild)
        if manage and perms.manage_guild:
            return "staff"
        if ids and any(r.id in ids for r in member.roles):
            return "staff"
        return None

    async def has_admin(self, guild, user_id):
        level = await self.access_level(guild, user_id)
        return level in ("admin", "guild_owner")

    async def _entries(self, sess):
        """Servers to consider for this user: the Discord list from login, plus any bot server the
        user is actually a member of (so servers joined/added after login still show up).

        This checks the bot's cached member list first and only falls back to a live Discord API
        call (via self._member) for a guild where that cache doesn't have the user yet - which is
        exactly the case right after the bot joins a new server, before member data has finished
        syncing in. Without this live fallback, a brand-new server could stay invisible here
        indefinitely even though the user is really in it and really an admin."""
        entries = list(sess["guilds"])
        known = {e["id"] for e in entries}
        uid = sess["user"]["id"]
        for g in self.bot.guilds:
            if str(g.id) not in known and await self._member(g, uid) is not None:
                entries.append({"id": str(g.id), "name": g.name, "icon": g.icon.key if g.icon else None, "admin": None})
        return entries

    async def _entry_level(self, guild, entry, user_id):
        # Discord told us at login this user is not an admin there: only worth checking if staff access is on.
        if entry.get("admin") is False and not self.has_staff_config(guild):
            return None
        return await self.access_level(guild, user_id)

    async def accessible_guilds(self, sess):
        """Guilds where the bot is present AND the user is (live) an administrator or configured staff."""
        found = []
        for entry in await self._entries(sess):
            guild = self.bot.get_guild(int(entry["id"]))
            if guild and await self._entry_level(guild, entry, sess["user"]["id"]):
                found.append(guild)
        return found

    async def guild_for(self, request, admin_only=False, section=None, guild_owner_only=False,
                         staff_read_only=False):
        """Resolves {gid} for a per-guild route and enforces, server-side, every rule of the
        4-tier rank system. This is the single choke point every protected per-guild API route
        goes through - the frontend's nav/section visibility is a convenience only.

        section:          the dashboard section this route belongs to (e.g. "ai-chat", "access").
                           Used to (a) confine "staff" callers to STAFF_ALLOWED_SECTIONS, and
                           (b) require guild-owner (or the real bot owner) for GUILD_OWNER_SECTIONS.
        admin_only:        caller must be at least 'admin' (Administrator permission or the
                           real guild owner). Irrelevant for a GUILD_OWNER_SECTIONS section,
                           which always demands 'guild_owner' (or the real bot owner) regardless
                           of this flag.
        guild_owner_only:  caller must be the real Discord guild owner - or the real bot owner -
                           even for a section not listed in GUILD_OWNER_SECTIONS.
        staff_read_only:   this route changes data - staff may view a STAFF_ALLOWED_SECTIONS
                           section, but may never save/modify it ("No unauthorized modifications").
        """
        gid = v_snowflake(request.match_info["gid"], "Server")
        guild = self.bot.get_guild(gid)
        if guild is None:
            raise ApiError(404, "Vexor is not in that server.")

        uid = request["sess"]["user"]["id"]
        level = await self.access_level(guild, uid)

        # The real bot owner can always reach a guild-owner-exclusive section for ANY server,
        # exactly like that server's own Discord owner - even in a server where the bot owner
        # holds no special Discord permissions (or isn't a member at all). This is checked
        # fresh against bot.is_owner every request, the same source of truth require_bot_owner()
        # uses; it never widens what a guild owner, admin or staff can do for OTHER sections.
        is_guild_owner_section = section in GUILD_OWNER_SECTIONS
        if level != "guild_owner" and (is_guild_owner_section or guild_owner_only):
            if await self.bot.is_owner(self.bot.get_user(uid) or discord.Object(id=uid)):
                request["level"] = "owner"
                return guild

        if level is None:
            raise ApiError(403, "You need Administrator permission or a dashboard staff role in that server.")

        # Staff are confined to their allowed sections, full stop - never trust a section the
        # frontend hides from them to also be hidden from a direct API/URL request.
        if level == "staff" and section is not None and section not in STAFF_ALLOWED_SECTIONS:
            raise ApiError(403, "Your dashboard role does not have access to this section.")
        if level == "staff" and staff_read_only:
            raise ApiError(403, "Staff can view this section but cannot make changes.")

        if is_guild_owner_section or guild_owner_only:
            if level != "guild_owner":
                raise ApiError(403, "This section is exclusive to this server's actual Discord owner.")
        elif admin_only and RANK_ORDER[level] < RANK_ORDER["admin"]:
            raise ApiError(403, "Only server administrators can change this.")

        request["level"] = level
        return guild

    async def owner_guild_for(self, request):
        """Resolves {gid} for an Owner Only route, with no per-guild
        permission check at all - this is reached only after
        require_bot_owner() has already confirmed the caller is the real
        bot owner (bot.is_owner), so being an admin, staff, or even a
        member of that specific guild is irrelevant here. Never call this
        from a non-owner-gated route; every caller must call
        require_bot_owner(request) first."""
        gid = v_snowflake(request.match_info["gid"], "Server")
        guild = self.bot.get_guild(gid)
        if guild is None:
            raise ApiError(404, "Vexor is not in that server.")
        request["level"] = "owner"
        return guild

    async def require_bot_owner(self, request):
        """Backend gate for the Owner Only dashboard category. This checks
        the real bot owner/team via discord.py's bot.is_owner (the exact
        same source of truth /muchupdate and /datacentre already use) -
        never guild Administrator permissions, which are irrelevant here.
        Every owner-only API route below calls this first, so hiding the
        UI is only a convenience: access is enforced here regardless of
        what the frontend shows."""
        uid = request["sess"]["user"]["id"]
        user = self.bot.get_user(uid) or discord.Object(id=uid)
        if not await self.bot.is_owner(user):
            raise ApiError(403, "This section is restricted to the bot owner.")

    # ==============================================================
    # helpers
    # ==============================================================

    async def body(self, request):
        try:
            data = await request.json()
        except Exception:
            raise ApiError(400, "Invalid JSON body.")
        if not isinstance(data, dict):
            raise ApiError(400, "Expected a JSON object.")
        return data

    def text_channel(self, guild, value, label="Channel", need_send=True):
        """Returns a TextChannel in this guild, or None when value is null/empty."""
        if value in (None, ""):
            return None
        channel = guild.get_channel(v_snowflake(value, label))
        if not isinstance(channel, discord.TextChannel):
            raise ApiError(400, f"{label} must be a text channel in this server.")
        if need_send:
            perms = channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages and perms.embed_links):
                raise ApiError(400, f"I need View Channel, Send Messages and Embed Links in #{channel.name}.")
        return channel

    def channels_payload(self, guild):
        return [
            {"id": str(c.id), "name": c.name}
            for c in sorted(guild.text_channels, key=lambda c: c.position)
        ]

    def roles_payload(self, guild):
        return [
            {"id": str(r.id), "name": r.name, "color": f"#{r.color.value:06x}" if r.color.value else None,
             "managed": r.managed}
            for r in sorted(guild.roles, key=lambda r: -r.position) if not r.is_default()
        ]

    def person(self, guild, user_id):
        member = guild.get_member(user_id)
        if member:
            return {"id": str(user_id), "name": member.display_name, "avatar": member.display_avatar.url}
        user = self.bot.get_user(user_id)
        if user:
            return {"id": str(user_id), "name": user.name, "avatar": user.display_avatar.url}
        return {"id": str(user_id), "name": f"User {user_id}", "avatar": None}

    def audit(self, request, guild, action, detail):
        sess = request["sess"]
        self.db.execute(
            "INSERT INTO dashboard_audit (guild_id, user_id, user_name, action, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (guild.id, sess["user"]["id"], sess["user"]["name"], action, detail[:500], iso_now()),
        )
        self.db.commit()
        log.info("Dashboard: %s (%s) %s in %s: %s", sess["user"]["name"], sess["user"]["id"], action, guild.id, detail)

    def audit_rows(self, guild_ids, limit=25, prefix=None):
        if not guild_ids:
            return []
        marks = ",".join("?" * len(guild_ids))
        sql = f"SELECT guild_id, user_name, action, detail, created_at FROM dashboard_audit WHERE guild_id IN ({marks})"
        args = list(guild_ids)
        if prefix:
            sql += " AND action LIKE ?"
            args.append(prefix + "%")
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [
            {"guild_id": str(r["guild_id"]), "user": r["user_name"], "action": r["action"],
             "detail": r["detail"], "at": r["created_at"]}
            for r in self.db.execute(sql, args).fetchall()
        ]

    def audit_categories(self, guild_id):
        """Distinct top-level categories ("verify", "moderation",
        "welcome", ...) seen in this guild's audit history, taken from
        the part of each action name before its first dot - every
        self.audit(...) call across the dashboard names its action
        "<category>.<thing>", so this never needs a separate list to
        maintain by hand."""
        rows = self.db.execute(
            "SELECT DISTINCT action FROM dashboard_audit WHERE guild_id=?", (guild_id,)
        ).fetchall()
        return sorted({r["action"].split(".", 1)[0] for r in rows})

    def audit_log_page(self, guild_id, limit=50, category=None, q=None):
        """The full, searchable/filterable audit log for one guild -
        every self.audit(...) call anywhere in the dashboard ends up
        here, not just one module's. audit_rows() above stays as-is
        (it's embedded, unfiltered, in a couple of existing pages);
        this is the backing query for the dedicated Audit Log page."""
        sql = "SELECT id, user_name, action, detail, created_at FROM dashboard_audit WHERE guild_id=?"
        args = [guild_id]

        if category:
            sql += " AND (action = ? OR action LIKE ?)"
            args += [category, category + ".%"]

        if q:
            like = f"%{q}%"
            sql += " AND (action LIKE ? OR detail LIKE ? OR user_name LIKE ?)"
            args += [like, like, like]

        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)

        return [
            {"id": r["id"], "user": r["user_name"], "action": r["action"],
             "detail": r["detail"], "at": r["created_at"]}
            for r in self.db.execute(sql, args).fetchall()
        ]

    async def api_audit_log(self, request):
        """GET /guilds/{gid}/audit-log?limit=&category=&q= - the full
        history of dashboard changes for this server: every module's
        self.audit(...) call, not just verification's. Any staff/admin
        with dashboard access to this guild can view it (read-only;
        guild_for() with no admin_only is the same access level the
        rest of the server's own pages use)."""
        guild = await self.guild_for(request, section="audit-log")

        limit = v_int(request.query.get("limit") or "50", 1, 300, "Limit")
        category = (request.query.get("category") or "").strip() or None
        q = (request.query.get("q") or "").strip()[:100] or None

        return web.json_response({
            "entries": self.audit_log_page(guild.id, limit, category, q),
            "categories": self.audit_categories(guild.id),
        })

    def leveling(self):
        module = sys.modules.get("commands.leveling")
        if module is None:
            raise ApiError(503, "The leveling extension is not loaded.")
        return module

    def reaction_roles(self):
        module = sys.modules.get("commands.reaction_roles")
        if module is None:
            raise ApiError(503, "The reaction roles extension is not loaded.")
        return module

    def welcome(self):
        module = sys.modules.get("commands.welcome")
        if module is None:
            raise ApiError(503, "The welcome extension is not loaded.")
        return module

    def verify(self):
        module = sys.modules.get("commands.verify")
        if module is None:
            raise ApiError(503, "The verify extension is not loaded.")
        return module

    def economy(self):
        module = sys.modules.get("commands.economy")
        if module is None:
            raise ApiError(503, "The economy extension is not loaded.")
        return module

    def ai_chat_module(self):
        module = sys.modules.get("commands.ai_chat")
        if module is None:
            raise ApiError(503, "The AI chat extension is not loaded.")
        return module

    # ==============================================================
    # auth routes
    # ==============================================================

    @staticmethod
    def static_missing():
        """Names of frontend files that are not on disk (should always be empty)."""
        return [name for name in STATIC_FILES if not (STATIC_DIR / name).is_file()]

    async def page(self, request):
        if self.missing:
            text = ("Dashboard is not configured yet. Add these environment variables on Render and redeploy: "
                    + ", ".join(self.missing))
            return web.Response(text=text, status=503)
        missing_files = self.static_missing()
        if missing_files:
            log.error("Dashboard frontend files are missing from %s: %s", STATIC_DIR, ", ".join(missing_files))
            return web.Response(
                text=("The dashboard is running but its frontend files are missing on the server: "
                      + ", ".join(f"dashboard/static/{n}" for n in missing_files)
                      + ". Commit the dashboard/static folder to GitHub and redeploy."),
                status=503)
        return web.FileResponse(STATIC_DIR / "index.html")

    async def login(self, request):
        if self.missing:
            raise web.HTTPFound("/dashboard")
        state = secrets.token_urlsafe(24)
        url = "https://discord.com/oauth2/authorize?" + urlencode({
            "client_id": self.client_id, "response_type": "code", "scope": "identify guilds",
            "redirect_uri": self.redirect_uri, "state": state, "prompt": "none",
        })
        response = web.HTTPFound(url)
        self._set_cookie(response, STATE_COOKIE, self._sign(state), 600)
        raise response

    async def callback(self, request):
        def fail(reason):
            response = web.HTTPFound(f"/dashboard?error={reason}")
            response.del_cookie(STATE_COOKIE, path="/")
            return response

        if self.missing:
            raise web.HTTPFound("/dashboard")
        if request.query.get("error"):
            raise fail("denied")

        state = self._unsign(request.cookies.get(STATE_COOKIE))
        code = request.query.get("code")
        if not state or not code or not hmac.compare_digest(state, request.query.get("state", "")):
            raise fail("state")

        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as http:
                async with http.post(f"{DISCORD_API}/oauth2/token", data={
                    "client_id": self.client_id, "client_secret": self.client_secret,
                    "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
                }) as resp:
                    if resp.status != 200:
                        log.warning("OAuth token exchange failed with HTTP %s", resp.status)
                        raise fail("login_failed")
                    token = (await resp.json())["access_token"]

                headers = {"Authorization": f"Bearer {token}"}
                async with http.get(f"{DISCORD_API}/users/@me", headers=headers) as resp:
                    if resp.status != 200:
                        raise fail("login_failed")
                    me = await resp.json()
                async with http.get(f"{DISCORD_API}/users/@me/guilds", headers=headers) as resp:
                    if resp.status != 200:
                        raise fail("login_failed")
                    guilds = await resp.json()
        except web.HTTPException:
            raise
        except Exception:
            log.exception("OAuth login failed.")
            raise fail("login_failed")

        # The access token is intentionally discarded; permissions are re-checked live later.
        admin_guilds = [
            {"id": g["id"], "name": g["name"], "icon": g.get("icon"),
             "admin": bool(g.get("owner") or int(g.get("permissions", 0)) & ADMINISTRATOR)}
            for g in guilds
        ]

        now = time.time()
        for sid in [k for k, v in self.sessions.items() if v["exp"] < now]:
            self.sessions.pop(sid, None)
        self.db.execute("DELETE FROM dashboard_sessions WHERE exp < ?", (now,))

        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = {
            "user": {"id": int(me["id"]), "name": me.get("global_name") or me["username"], "avatar": (
                f"https://cdn.discordapp.com/avatars/{me['id']}/{me['avatar']}.png?size=128"
                if me.get("avatar") else None)},
            "guilds": admin_guilds, "csrf": secrets.token_urlsafe(24),
            "exp": now + SESSION_TTL, "hits": [],
        }
        self._persist_session(sid, self.sessions[sid])

        response = web.HTTPFound("/dashboard")
        self._set_cookie(response, SESSION_COOKIE, self._sign(sid), SESSION_TTL)
        response.del_cookie(STATE_COOKIE, path="/")
        raise response

    async def logout(self, request):
        sid = self._unsign(request.cookies.get(SESSION_COOKIE))
        if sid:
            self._drop_session(sid)
        response = web.json_response({"ok": True})
        response.del_cookie(SESSION_COOKIE, path="/")
        return response

    # ==============================================================
    # middleware
    # ==============================================================

    @web.middleware
    async def middleware(self, request, handler):
        path = request.path
        try:
            if path.startswith(API_PREFIX):
                if self.missing:
                    raise ApiError(503, "Dashboard is not configured.")
                sess = self.session(request)
                if not sess:
                    raise ApiError(401, "Please log in with Discord.")
                request["sess"] = sess

                if request.method not in ("GET", "HEAD"):
                    origin = request.headers.get("Origin")
                    if origin and origin.rstrip("/") != self.origin:
                        raise ApiError(403, "Cross-origin request blocked.")
                    token = request.headers.get("X-CSRF-Token", "")
                    if not hmac.compare_digest(token, sess["csrf"]):
                        raise ApiError(403, "Invalid CSRF token. Refresh the page.")
                    now = time.time()
                    sess["hits"] = [t for t in sess["hits"] if now - t < 60]
                    if len(sess["hits"]) >= 90:
                        raise ApiError(429, "Too many changes. Slow down for a minute.")
                    sess["hits"].append(now)

            response = await handler(request)

        except ApiError as exc:
            response = web.json_response({"error": exc.message}, status=exc.status)
        except web.HTTPException as exc:
            if exc.status == 404 and path.startswith("/dashboard"):
                log.warning("Dashboard 404: no route or file for %s %s", request.method, path)
            raise
        except Exception:
            log.exception("Dashboard request failed: %s %s", request.method, path)
            response = web.json_response({"error": "Internal server error."}, status=500)

        if path.startswith("/dashboard"):
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "same-origin"
            response.headers["Cache-Control"] = "no-store" if path.startswith(API_PREFIX) else "no-cache"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' https://cdn.discordapp.com data:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
        return response

    # ==============================================================
    # API: me / overview / servers
    # ==============================================================

    async def api_me(self, request):
        sess = request["sess"]
        uid = sess["user"]["id"]
        guilds = []
        for entry in await self._entries(sess):
            guild = self.bot.get_guild(int(entry["id"]))
            level = await self._entry_level(guild, entry, uid) if guild else None
            invite = None
            if guild and not level:
                continue
            if not guild:
                if not entry.get("admin"):
                    continue  # only administrators are offered an invite link
                level = "admin"
                invite = "https://discord.com/oauth2/authorize?" + urlencode({
                    "client_id": self.client_id, "scope": "bot applications.commands",
                    "permissions": 8, "guild_id": entry["id"], "disable_guild_select": "true"})
            guilds.append({
                "id": entry["id"], "name": entry["name"],
                "icon": (f"https://cdn.discordapp.com/icons/{entry['id']}/{entry['icon']}.png?size=128"
                         if entry.get("icon") else None),
                "bot_present": bool(guild), "invite": invite, "level": level,
                # Which guild-owner-exclusive sections (see GUILD_OWNER_SECTIONS) this user can
                # reach for THIS guild. Every real Discord guild owner gets all of them for their
                # own server automatically - this is purely what the frontend uses to decide what
                # to show; every section is still re-checked server-side on every request regardless.
                "whitelisted_sections": sorted(GUILD_OWNER_SECTIONS) if (guild and level == "guild_owner") else [],
            })
        user = sess["user"]
        # UI-only convenience flag. The Owner Only section is hidden when
        # this is false, but every /owner/* route re-checks bot.is_owner()
        # itself server-side - this flag never grants access on its own.
        is_owner = await self.bot.is_owner(self.bot.get_user(uid) or discord.Object(id=uid))
        return web.json_response({
            "user": {"id": str(user["id"]), "name": user["name"], "avatar": user["avatar"]},
            "csrf": sess["csrf"], "guilds": guilds, "is_owner": is_owner,
        })

    async def api_overview(self, request):
        bot = self.bot
        sess = request["sess"]
        guilds = await self.accessible_guilds(sess)
        ids = [g.id for g in guilds]

        latency = bot.latency
        slash = sum(1 for _ in self._walk_slash(bot.tree.get_commands()))

        # Real warning activity across the servers this user manages.
        days = [(datetime.now(timezone.utc) - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(13, -1, -1)]
        per_day = {d: 0 for d in days}
        activity = []
        if ids:
            marks = ",".join("?" * len(ids))
            for row in self.db.execute(
                f"SELECT guild_id, user_id, reason, created_at FROM warnings "
                f"WHERE guild_id IN ({marks}) ORDER BY id DESC LIMIT 400", ids).fetchall():
                day = row["created_at"][:10]
                if day in per_day:
                    per_day[day] += 1
                if len(activity) < 10:
                    guild = bot.get_guild(row["guild_id"])
                    activity.append({"type": "warning", "guild": guild.name if guild else str(row["guild_id"]),
                                     "text": f"Warning issued: {row['reason'][:80]}", "at": row["created_at"]})
            for row in self.audit_rows(ids, 10):
                guild = bot.get_guild(int(row["guild_id"]))
                activity.append({"type": "dashboard", "guild": guild.name if guild else row["guild_id"],
                                 "text": f"{row['user']} · {row['action']}: {row['detail'][:80]}", "at": row["at"]})
        activity.sort(key=lambda a: a["at"], reverse=True)

        return web.json_response({
            "bot": {
                "online": bot.is_ready() and not bot.is_closed(),
                "name": str(bot.user) if bot.user else None,
                "avatar": bot.user.display_avatar.url if bot.user else None,
                "latency_ms": round(latency * 1000) if math.isfinite(latency) else None,
                "guilds": len(bot.guilds),
                "members": sum(g.member_count or 0 for g in bot.guilds),
                "slash_commands": slash,
                "prefix_commands": len(bot.commands),
            },
            "your_servers": len(guilds),
            "your_members": sum(g.member_count or 0 for g in guilds),
            "warnings_per_day": [{"day": d, "count": per_day[d]} for d in days],
            "activity": activity[:12],
        })

    async def api_guild(self, request):
        guild = await self.guild_for(request, section="server")
        owner = self.person(guild, guild.owner_id) if guild.owner_id else None
        me = guild.me
        return web.json_response({
            "id": str(guild.id), "name": guild.name,
            "icon": guild.icon.url if guild.icon else None,
            "members": guild.member_count, "owner": owner,
            "text_channels": len(guild.text_channels), "voice_channels": len(guild.voice_channels),
            "roles": len(guild.roles) - 1, "boost_level": guild.premium_tier,
            "created_at": guild.created_at.isoformat(),
            "channels": self.channels_payload(guild),
            "role_list": self.roles_payload(guild),
            "bot_avatar": me.display_avatar.url if me else None,
            # True only when Vexor has an avatar set that's specific to
            # THIS server (Discord's per-guild bot avatar feature) - False
            # means it's currently showing its normal global avatar here.
            "bot_avatar_is_server_specific": bool(me and getattr(me, "guild_avatar", None)),
            "max_avatar_mb": MAX_AVATAR_BYTES // (1024 * 1024),
            "bot_banner": (getattr(me, "banner", None).url if me and getattr(me, "banner", None) else None),
            # True only when Vexor has a banner set that's specific to
            # THIS server (Discord's per-guild member banner feature).
            "bot_banner_is_server_specific": bool(me and getattr(me, "banner", None)),
            "max_banner_mb": MAX_AVATAR_BYTES // (1024 * 1024),
        })

    async def api_server_avatar(self, request):
        """Sets Vexor's avatar for THIS server only, via Discord's
        per-guild bot avatar feature (PATCH /guilds/:id/members/@me,
        exposed by discord.py as Member.edit(avatar=...) on guild.me).
        This never touches the bot's normal, global avatar used in every
        other server - it only overrides what's shown here."""
        guild = await self.guild_for(request, admin_only=True, section="server")
        me = guild.me
        if me is None:
            raise ApiError(503, "Vexor's member info for this server isn't loaded yet - try again in a moment.")

        data = await self.body(request)
        image = v_image_data_url(data.get("image"), "Avatar")

        try:
            await me.edit(avatar=image)
        except TypeError:
            raise ApiError(503, "This deployment's discord.py version doesn't support per-server avatars (needs discord.py 2.4 or newer).")
        except discord.Forbidden:
            raise ApiError(403, "Vexor doesn't have permission to change its own avatar in this server.")
        except discord.HTTPException as exc:
            raise ApiError(400, f"Discord rejected that image: {getattr(exc, 'text', None) or exc}")

        self.audit(request, guild, "server.avatar.set", "Updated Vexor's avatar for this server only")
        return web.json_response({
            "bot_avatar": me.display_avatar.url,
            "bot_avatar_is_server_specific": bool(getattr(me, "guild_avatar", None)),
        })

    async def api_server_avatar_reset(self, request):
        guild = await self.guild_for(request, admin_only=True, section="server")
        me = guild.me
        if me is None:
            raise ApiError(503, "Vexor's member info for this server isn't loaded yet - try again in a moment.")

        try:
            await me.edit(avatar=None)
        except TypeError:
            raise ApiError(503, "This deployment's discord.py version doesn't support per-server avatars (needs discord.py 2.4 or newer).")
        except discord.Forbidden:
            raise ApiError(403, "Vexor doesn't have permission to change its own avatar in this server.")
        except discord.HTTPException as exc:
            raise ApiError(400, f"Discord rejected that request: {getattr(exc, 'text', None) or exc}")

        self.audit(request, guild, "server.avatar.reset", "Reset Vexor's avatar to the global default in this server")
        return web.json_response({
            "bot_avatar": me.display_avatar.url,
            "bot_avatar_is_server_specific": bool(getattr(me, "guild_avatar", None)),
        })

    async def api_server_banner(self, request):
        """Sets Vexor's profile banner for THIS server only, via Discord's
        per-guild member banner feature (PATCH /guilds/:id/members/@me,
        exposed by discord.py as Member.edit(banner=...) on guild.me).
        This never touches the bot's normal, global banner used in every
        other server - it only overrides what's shown here."""
        guild = await self.guild_for(request, admin_only=True, section="server")
        me = guild.me
        if me is None:
            raise ApiError(503, "Vexor's member info for this server isn't loaded yet - try again in a moment.")

        data = await self.body(request)
        image = v_image_data_url(data.get("image"), "Banner")

        try:
            await me.edit(banner=image)
        except TypeError:
            raise ApiError(503, "This deployment's discord.py version doesn't support per-server banners (needs discord.py 2.4 or newer).")
        except discord.Forbidden:
            raise ApiError(403, "Vexor doesn't have permission to change its own banner in this server.")
        except discord.HTTPException as exc:
            raise ApiError(400, f"Discord rejected that image: {getattr(exc, 'text', None) or exc}")

        banner = getattr(me, "banner", None)
        self.audit(request, guild, "server.banner.set", "Updated Vexor's banner for this server only")
        return web.json_response({
            "bot_banner": banner.url if banner else None,
            "bot_banner_is_server_specific": bool(banner),
        })

    async def api_server_banner_reset(self, request):
        guild = await self.guild_for(request, admin_only=True, section="server")
        me = guild.me
        if me is None:
            raise ApiError(503, "Vexor's member info for this server isn't loaded yet - try again in a moment.")

        try:
            await me.edit(banner=None)
        except TypeError:
            raise ApiError(503, "This deployment's discord.py version doesn't support per-server banners (needs discord.py 2.4 or newer).")
        except discord.Forbidden:
            raise ApiError(403, "Vexor doesn't have permission to change its own banner in this server.")
        except discord.HTTPException as exc:
            raise ApiError(400, f"Discord rejected that request: {getattr(exc, 'text', None) or exc}")

        banner = getattr(me, "banner", None)
        self.audit(request, guild, "server.banner.reset", "Reset Vexor's banner to the global default in this server")
        return web.json_response({
            "bot_banner": banner.url if banner else None,
            "bot_banner_is_server_specific": bool(banner),
        })

    # ==============================================================
    # API: moderation
    # ==============================================================

    async def api_moderation(self, request):
        guild = await self.guild_for(request, section="moderation")
        user_filter = request.query.get("user", "").strip()
        sql = "SELECT id, user_id, moderator_id, reason, created_at FROM warnings WHERE guild_id=?"
        args = [guild.id]
        if user_filter.isdigit():
            sql += " AND user_id=?"
            args.append(int(user_filter))
        rows = self.db.execute(sql + " ORDER BY id DESC LIMIT 100", args).fetchall()
        total = self.db.execute("SELECT COUNT(*) AS n FROM warnings WHERE guild_id=?", (guild.id,)).fetchone()["n"]
        top = self.db.execute(
            "SELECT user_id, COUNT(*) AS n FROM warnings WHERE guild_id=? GROUP BY user_id ORDER BY n DESC LIMIT 5",
            (guild.id,)).fetchall()
        channel_id = self.get_config(guild.id, "log_moderation")
        return web.json_response({
            "log_channel": str(channel_id) if channel_id else None,
            "channels": self.channels_payload(guild),
            "total_warnings": total,
            "top_warned": [{"user": self.person(guild, r["user_id"]), "count": r["n"]} for r in top],
            "warnings": [{
                "id": r["id"], "user": self.person(guild, r["user_id"]),
                "moderator": self.person(guild, r["moderator_id"]),
                "reason": r["reason"], "at": r["created_at"],
            } for r in rows],
            "audit": self.audit_rows([guild.id], 20),
            "commands": [c for c in self._collect_commands() if c["category"] == "Moderation"],
        })

    async def api_moderation_config(self, request):
        guild = await self.guild_for(request, section="moderation")
        data = await self.body(request)
        channel = self.text_channel(guild, data.get("log_channel"), "Moderation log channel")
        self.set_config(guild.id, "log_moderation", channel.id if channel else "")
        self.audit(request, guild, "moderation.log_channel", f"#{channel.name}" if channel else "disabled")
        return web.json_response({"ok": True})

    async def api_warning_delete(self, request):
        guild = await self.guild_for(request, section="moderation")
        wid = v_int(request.match_info["wid"], 1, 2 ** 63 - 1, "Warning")
        cursor = self.db.execute("DELETE FROM warnings WHERE id=? AND guild_id=?", (wid, guild.id))
        self.db.commit()
        if cursor.rowcount == 0:
            raise ApiError(404, "Warning not found.")
        self.audit(request, guild, "warning.delete", f"Removed warning #{wid}")
        return web.json_response({"ok": True})

    # ==============================================================
    # API: protection (anti-spam / mention spam) + security
    # ==============================================================

    PROTECTION_FIELDS = {
        "spam_limit": (3, 20, 6), "spam_window": (2, 30, 5),
        "mention_limit": (2, 15, 5), "security_timeout": (1, 1440, 5),
    }

    def _protection(self, guild):
        channel_id = self.get_config(guild.id, "log_security")
        data = {
            "enabled": self.get_config(guild.id, "security_enabled", "true") != "false",
            "log_channel": str(channel_id) if channel_id else None,
            "limits": {k: {"min": lo, "max": hi, "value": self.get_number(guild.id, k, d)}
                       for k, (lo, hi, d) in self.PROTECTION_FIELDS.items()},
            "channels": self.channels_payload(guild),
            "exempt": "Members with Administrator or Manage Messages are exempt.",
        }
        quarantine = {"available": False}
        module = sys.modules.get("commands.quarantine")
        if module is not None:
            try:
                cfg = module.get_config(guild.id)
                quarantine = {
                    "available": True, "configured": bool(cfg and cfg["role_id"]),
                    "quarantined_members": module.get_quarantined_count(guild.id),
                    "honeypot_channel": str(cfg["honeypot_channel_id"]) if cfg and cfg["honeypot_channel_id"] else None,
                    "review_channel": str(cfg["review_channel_id"]) if cfg and cfg["review_channel_id"] else None,
                }
            except Exception:
                log.exception("Could not read quarantine status.")
        data["quarantine"] = quarantine
        return data

    async def api_protection(self, request):
        guild = await self.guild_for(request, section="automod")
        return web.json_response(self._protection(guild))

    async def api_protection_save(self, request):
        guild = await self.guild_for(request, section="automod")
        data = await self.body(request)
        changes = []

        if "enabled" in data:
            enabled = v_bool(data["enabled"], "Enabled")
            self.set_config(guild.id, "security_enabled", str(enabled).lower())
            changes.append(f"enabled={enabled}")

        for key, (lo, hi, _) in self.PROTECTION_FIELDS.items():
            if key in data:
                value = v_int(data[key], lo, hi, key.replace("_", " ").capitalize())
                self.set_config(guild.id, key, value)
                changes.append(f"{key}={value}")

        if "log_channel" in data:
            channel = self.text_channel(guild, data["log_channel"], "Security log channel")
            self.set_config(guild.id, "log_security", channel.id if channel else "")
            changes.append("log_security=" + (f"#{channel.name}" if channel else "disabled"))

        if not changes:
            raise ApiError(400, "Nothing to update.")
        self.audit(request, guild, "protection.update", ", ".join(changes))
        return web.json_response(self._protection(guild))

    # ==============================================================
    # API: logging
    # ==============================================================

    def _logging(self, guild):
        items = []
        for key in self.ctx["LOG_TYPES"]:
            channel_id = self.get_config(guild.id, f"log_{key}")
            channel = guild.get_channel(int(channel_id)) if channel_id and str(channel_id).isdigit() else None
            items.append({"key": key, "description": LOG_DESCRIPTIONS.get(key, ""),
                          "channel": str(channel.id) if channel else None,
                          "missing": bool(channel_id) and channel is None})
        return {"categories": items, "channels": self.channels_payload(guild)}

    async def api_logging(self, request):
        guild = await self.guild_for(request, section="logging")
        return web.json_response(self._logging(guild))

    async def api_logging_save(self, request):
        guild = await self.guild_for(request, section="logging")
        data = await self.body(request)
        key = data.get("key")
        if key not in self.ctx["LOG_TYPES"]:
            raise ApiError(400, "Unknown log category.")
        channel = self.text_channel(guild, data.get("channel"), "Log channel")
        self.set_config(guild.id, f"log_{key}", channel.id if channel else "")
        self.audit(request, guild, "logging.update", f"{key} -> " + (f"#{channel.name}" if channel else "disabled"))
        return web.json_response(self._logging(guild))

    # ==============================================================
    # API: dashboard access (staff roles) - administrators only
    # ==============================================================

    def _access(self, guild):
        ids, manage = self.staff_config(guild)
        return {
            "roles": [r for r in self.roles_payload(guild) if not r["managed"]],
            "staff_roles": [str(i) for i in sorted(ids)],
            "manage_guild": manage,
            "note": "Administrators and the server owner always have access. Staff get every dashboard page "
                    "except this one, so only grant roles you trust to configure Vexor.",
        }

    async def api_access(self, request):
        guild = await self.guild_for(request, admin_only=True, section="access")
        return web.json_response(self._access(guild))

    async def api_access_save(self, request):
        guild = await self.guild_for(request, admin_only=True, section="access")
        data = await self.body(request)
        changes = []
        if "roles" in data:
            raw = data["roles"]
            if not isinstance(raw, list) or len(raw) > 25:
                raise ApiError(400, "Pick up to 25 roles.")
            valid = {r.id: r for r in guild.roles if not r.is_default() and not r.managed}
            ids = []
            for item in raw:
                rid = v_snowflake(item, "Role")
                if rid not in valid:
                    raise ApiError(400, "One of the selected roles no longer exists.")
                if rid not in ids:
                    ids.append(rid)
            self.set_config(guild.id, STAFF_ROLES_KEY, ",".join(str(i) for i in ids))
            changes.append("roles: " + (", ".join(valid[i].name for i in ids) or "none"))
        if "manage_guild" in data:
            manage = v_bool(data["manage_guild"], "Manage Server access")
            self.set_config(guild.id, STAFF_MANAGE_KEY, str(manage).lower())
            changes.append(f"manage server: {'on' if manage else 'off'}")
        if not changes:
            raise ApiError(400, "Nothing to save.")
        self.audit(request, guild, "access.update", "; ".join(changes))
        return web.json_response(self._access(guild))

    # ==============================================================
    # API: AI chatbot (Groq)
    # ==============================================================

    def _ai(self, guild):
        mod = self.ai_chat_module()
        raw = self.get_config(guild.id, "ai_channels", "") or ""
        selected = {int(item) for item in raw.split(",") if item.strip().isdigit()}
        valid_channels = self.channels_payload(guild)
        valid_ids = {c["id"] for c in valid_channels}

        # Resolve the active preset through the cog's own fallback logic
        # (including the legacy free-text "ai_personality" -> "custom"
        # migration) rather than duplicating it here.
        cog = self.bot.get_cog("AIChat")
        mod_preset = self.get_config(guild.id, "ai_personality_preset")
        active_preset = cog.get_personality_preset(guild.id) if cog else (
            mod_preset if mod_preset in mod.PERSONALITY_PRESET_NAMES else mod.DEFAULT_PERSONALITY_PRESET
        )

        return {
            "enabled": self.get_config(guild.id, "ai_enabled", "false") == "true",
            "configured": bool(mod.GROQ_API_KEY),
            "provider": "Groq",
            "model": mod.GROQ_MODEL or None,
            "model_note": "The model is set bot-wide via the GROQ_MODEL environment variable, not per server.",
            "allow_swearing": self.get_config(guild.id, "ai_allow_swearing", "false") == "true",
            "allow_swearing_note": "Off: Vexor keeps language completely clean. On: Vexor may occasionally "
                                    "drop a mild word if it fits naturally - sparingly, never slurs, never "
                                    "aimed at a person. Applies no matter which personality preset is active.",
            "memory_turns": self.get_number(guild.id, "ai_memory_turns", mod.DEFAULT_MEMORY_TURNS),
            "min_memory_turns": mod.MIN_MEMORY_TURNS,
            "max_memory_turns": mod.MAX_MEMORY_TURNS,
            "channels": valid_channels,
            "selected_channels": [str(i) for i in sorted(selected) if str(i) in valid_ids],
            "mention_note": "Outside the channels picked below, I only reply when pinged or replied to.",
            "name_trigger": self.get_config(guild.id, "ai_name_trigger", "") or "",
            "max_name_trigger_length": mod.MAX_NAME_TRIGGER_LENGTH,
            "name_trigger_note": "Saying this word also wakes me up, no ping needed - on top of @mentions "
                                  "and the word \"Vexor\", which always work. Dashboard-only; it has nothing "
                                  "to do with my actual Discord nickname. Leave blank to turn this off.",
            "personality": {
                "active_preset": active_preset,
                "presets": [
                    {"id": name, "label": mod.PERSONALITY_PRESET_LABELS[name]}
                    for name in mod.PERSONALITY_PRESET_NAMES
                ],
                "custom_instructions": (
                    self.get_config(guild.id, "ai_custom_instructions")
                    or self.get_config(guild.id, "ai_personality")
                    or ""
                ),
                "max_custom_instructions_length": mod.MAX_CUSTOM_INSTRUCTIONS_LENGTH,
                "formality": self.get_config(guild.id, "ai_formality") or mod.DEFAULT_FORMALITY,
                "formality_options": [
                    {"id": v, "label": mod.FORMALITY_LABELS[v]} for v in mod.FORMALITY_LEVELS
                ],
                "humor": self.get_config(guild.id, "ai_humor") or mod.DEFAULT_HUMOR,
                "humor_options": [
                    {"id": v, "label": mod.HUMOR_LABELS[v]} for v in mod.HUMOR_LEVELS
                ],
                "response_length": self.get_config(guild.id, "ai_response_length") or mod.DEFAULT_RESPONSE_LENGTH,
                "response_length_options": [
                    {"id": v, "label": mod.RESPONSE_LENGTH_LABELS[v]} for v in mod.RESPONSE_LENGTHS
                ],
                "communication_style": self.get_config(guild.id, "ai_communication_style") or mod.DEFAULT_COMMUNICATION_STYLE,
                "communication_style_options": [
                    {"id": v, "label": mod.COMMUNICATION_STYLE_LABELS[v]} for v in mod.COMMUNICATION_STYLES
                ],
                "is_default": active_preset == mod.DEFAULT_PERSONALITY_PRESET,
            },
        }

    async def api_ai(self, request):
        # ai-chat is the one section STAFF_ALLOWED_SECTIONS lets staff view (read-only -
        # see api_ai_save's staff_read_only=True below). Admins and the real guild owner
        # keep full read/write access here exactly as before.
        guild = await self.guild_for(request, section="ai-chat")
        return web.json_response(self._ai(guild))

    async def api_ai_save(self, request):
        guild = await self.guild_for(request, section="ai-chat", staff_read_only=True)
        result = await self._apply_ai_settings(request, guild)
        self.audit(request, guild, "ai.settings", result["changes"])
        return web.json_response(result["payload"])

    async def _apply_ai_settings(self, request, guild):
        """Shared by api_ai_save (guild admin) and api_owner_server_ai_save
        (bot owner, any server). Validates and writes exactly the same
        fields the same way in both cases; only who is allowed to call it
        differs, and that's enforced by each caller before this runs."""
        mod = self.ai_chat_module()
        data = await self.body(request)
        changes = []

        if "enabled" in data:
            enabled = v_bool(data["enabled"], "Enabled")
            self.set_config(guild.id, "ai_enabled", "true" if enabled else "false")
            changes.append(f"enabled={enabled}")

        if "allow_swearing" in data:
            allow_swearing = v_bool(data["allow_swearing"], "Allow swearing")
            self.set_config(guild.id, "ai_allow_swearing", "true" if allow_swearing else "false")
            changes.append(f"allow_swearing={allow_swearing}")

        if data.get("reset_personality"):
            self.set_config(guild.id, "ai_personality", "")
            self.set_config(guild.id, "ai_personality_preset", mod.DEFAULT_PERSONALITY_PRESET)
            self.set_config(guild.id, "ai_custom_instructions", "")
            self.set_config(guild.id, "ai_formality", mod.DEFAULT_FORMALITY)
            self.set_config(guild.id, "ai_humor", mod.DEFAULT_HUMOR)
            self.set_config(guild.id, "ai_response_length", mod.DEFAULT_RESPONSE_LENGTH)
            self.set_config(guild.id, "ai_communication_style", mod.DEFAULT_COMMUNICATION_STYLE)
            self.set_config(guild.id, "ai_allow_swearing", "true" if mod.DEFAULT_ALLOW_SWEARING else "false")
            changes.append("personality reset to default")
        else:
            if "preset" in data:
                preset = data["preset"]
                if preset not in mod.PERSONALITY_PRESET_NAMES:
                    raise ApiError(400, "That isn't a valid personality preset.")
                self.set_config(guild.id, "ai_personality_preset", preset)
                changes.append(f"personality preset={preset}")

            if "custom_instructions" in data:
                instructions = (data["custom_instructions"] or "").strip()
                if len(instructions) > mod.MAX_CUSTOM_INSTRUCTIONS_LENGTH:
                    raise ApiError(400, f"Custom instructions must be {mod.MAX_CUSTOM_INSTRUCTIONS_LENGTH} characters or fewer.")
                self.set_config(guild.id, "ai_custom_instructions", instructions)
                # Clear the legacy field so it no longer shadows the new one.
                self.set_config(guild.id, "ai_personality", "")
                changes.append("custom instructions updated")

            if "formality" in data:
                formality = data["formality"]
                if formality not in mod.FORMALITY_LEVELS:
                    raise ApiError(400, "Invalid formality level.")
                self.set_config(guild.id, "ai_formality", formality)
                changes.append(f"formality={formality}")

            if "humor" in data:
                humor = data["humor"]
                if humor not in mod.HUMOR_LEVELS:
                    raise ApiError(400, "Invalid humor level.")
                self.set_config(guild.id, "ai_humor", humor)
                changes.append(f"humor={humor}")

            if "response_length" in data:
                length = data["response_length"]
                if length not in mod.RESPONSE_LENGTHS:
                    raise ApiError(400, "Invalid response length.")
                self.set_config(guild.id, "ai_response_length", length)
                changes.append(f"response_length={length}")

            if "communication_style" in data:
                style = data["communication_style"]
                if style not in mod.COMMUNICATION_STYLES:
                    raise ApiError(400, "Invalid communication style.")
                self.set_config(guild.id, "ai_communication_style", style)
                changes.append(f"communication_style={style}")

        if "memory_turns" in data:
            turns = v_int(data["memory_turns"], mod.MIN_MEMORY_TURNS, mod.MAX_MEMORY_TURNS, "Memory length")
            self.set_config(guild.id, "ai_memory_turns", turns)
            changes.append(f"memory_turns={turns}")

        if "channels" in data:
            raw = data["channels"]
            if not isinstance(raw, list) or len(raw) > 50:
                raise ApiError(400, "Pick up to 50 channels.")
            valid = {c["id"] for c in self.channels_payload(guild)}
            ids = []
            for item in raw:
                cid = v_snowflake(item, "Channel")
                if str(cid) not in valid:
                    raise ApiError(400, "One of the selected channels no longer exists.")
                if cid not in ids:
                    ids.append(cid)
            self.set_config(guild.id, "ai_channels", ",".join(str(i) for i in sorted(ids)))
            changes.append(f"channels={len(ids)} selected")

        if "name_trigger" in data:
            word = (data["name_trigger"] or "").strip()
            if word:
                if len(word) > mod.MAX_NAME_TRIGGER_LENGTH:
                    raise ApiError(400, f"Trigger word must be {mod.MAX_NAME_TRIGGER_LENGTH} characters or fewer.")
                if not mod._NAME_TRIGGER_WORD_RE.match(word):
                    raise ApiError(400, "Trigger word can only use letters, numbers, hyphens and underscores, with no spaces.")
            self.set_config(guild.id, "ai_name_trigger", word)
            changes.append(f"name_trigger={word or '(cleared)'}")

        if not changes:
            raise ApiError(400, "Nothing to save.")

        return {"changes": ", ".join(changes), "payload": self._ai(guild)}

    async def api_ai_reset_member(self, request):
        """Replaces the old /ai reset and /ai resetmember slash commands:
        an admin clears one member's AI conversation memory in this
        server. (There's no "reset my own memory" self-service command
        anymore either, by design - this whole feature is dashboard/
        admin-managed now, same as everything else under /ai.)"""
        guild = await self.guild_for(request, section="ai-chat", staff_read_only=True)
        data = await self.body(request)
        member_id = v_snowflake(data.get("member_id"), "Member")

        member = await self._member(guild, member_id)
        if member is None:
            raise ApiError(404, "That member isn't in this server.")

        removed = self._clear_ai_history(guild.id, member_id)

        self.audit(request, guild, "ai.reset_member", f"member={member_id}, messages={removed}")
        return web.json_response({"removed": removed, "member_id": str(member_id)})

    def _clear_ai_history(self, guild_id, user_id):
        with sqlite3.connect(self.ctx["DB_PATH"]) as db:
            cursor = db.execute(
                "DELETE FROM ai_memory WHERE guild_id=? AND user_id=?",
                (guild_id, user_id)
            )
            # Also clear the long-term memory store (name/notes) so "clear
            # this member's memory" really does clear everything remembered
            # about them, not just the recent rolling conversation window.
            db.execute(
                "DELETE FROM ai_user_memory WHERE guild_id=? AND user_id=?",
                (guild_id, user_id)
            )
            db.commit()
            return cursor.rowcount

    # ==============================================================
    # API: AI chatbot - User Personas (per-member relationship notes)
    #
    # All reading/writing goes through the AIChat cog's own
    # list_relationships/save_relationship/delete_relationship methods
    # (commands/ai_chat.py) instead of touching the ai_relationships
    # table directly here, so there's exactly one place that owns this
    # data's shape and validation - same pattern as ai_chat_module()
    # above for the preset/formality/etc. constants.
    # ==============================================================

    def _relationships_payload(self, guild):
        cog = self.bot.get_cog("AIChat")
        mod = self.ai_chat_module()
        rows = cog.list_relationships(guild.id) if cog else []
        relationships = [{
            "user": self.person(guild, int(row["user_id"])),
            "relationship": row["relationship"],
            "enabled": bool(row["enabled"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        } for row in rows]
        return {
            "relationships": relationships,
            "total": len(relationships),
            "active": sum(1 for r in relationships if r["enabled"]),
            "max_length": mod.MAX_RELATIONSHIP_LENGTH,
        }

    async def api_ai_relationships(self, request):
        guild = await self.guild_for(request, section="ai-chat")
        return web.json_response(self._relationships_payload(guild))

    async def api_ai_relationships_search(self, request):
        """Human-members-only search for the \"Discord member\" picker,
        same shape/limits as api_leveling_members's query search so a
        server with thousands of members doesn't have its full member
        list dumped to the dashboard."""
        guild = await self.guild_for(request, section="ai-chat")
        query = request.query.get("q", "").strip().lower()[:50]
        if not query:
            return web.json_response({"members": []})

        if query.isdigit():
            found = guild.get_member(int(query))
            members = [found] if (found and not found.bot) else []
        else:
            members = [
                m for m in guild.members
                if not m.bot and (query in m.display_name.lower() or query in m.name.lower())
            ][:8]

        return web.json_response({"members": [self.person(guild, m.id) for m in members]})

    async def api_ai_relationship_save(self, request):
        guild = await self.guild_for(request, section="ai-chat", staff_read_only=True)
        cog = self.bot.get_cog("AIChat")
        if cog is None:
            raise ApiError(503, "The AI chat extension is not loaded.")

        data = await self.body(request)
        member_id = v_snowflake(data.get("member_id"), "Member")
        member = await self._member(guild, member_id)
        if member is None:
            raise ApiError(404, "That member isn't in this server.")
        if member.bot:
            raise ApiError(400, "Relationships can only be set for human members, not bots.")

        enabled = v_bool(data.get("enabled", True), "Use relationship")

        try:
            cog.save_relationship(guild.id, member_id, data.get("relationship"), enabled)
        except ValueError as exc:
            raise ApiError(400, str(exc))

        self.audit(request, guild, "ai.relationship.save", f"member={member_id}, enabled={enabled}")
        return web.json_response(self._relationships_payload(guild))

    async def api_ai_relationship_delete(self, request):
        guild = await self.guild_for(request, section="ai-chat", staff_read_only=True)
        cog = self.bot.get_cog("AIChat")
        if cog is None:
            raise ApiError(503, "The AI chat extension is not loaded.")

        member_id = v_snowflake(request.match_info["uid"], "Member")
        removed = cog.delete_relationship(guild.id, member_id)
        if not removed:
            raise ApiError(404, "No saved relationship for that member.")

        self.audit(request, guild, "ai.relationship.delete", f"member={member_id}")
        return web.json_response(self._relationships_payload(guild))

    # ==============================================================
    # API: AI chatbot - Long-Term Memory (per-member, never time-trimmed)
    #
    # Same ownership pattern as User Personas above: all reading/writing
    # goes through the AIChat cog's own list_user_memories/save_user_memory/
    # delete_user_memory methods (commands/ai_chat.py), not the
    # ai_user_memory table directly here.
    # ==============================================================

    def _memories_payload(self, guild):
        cog = self.bot.get_cog("AIChat")
        mod = self.ai_chat_module()
        rows = cog.list_user_memories(guild.id) if cog else []
        memories = [{
            "user": self.person(guild, int(row["user_id"])),
            "name": row["name"],
            "notes": row["notes"],
            "updated_at": row["updated_at"],
        } for row in rows]
        return {
            "memories": memories,
            "total": len(memories),
            "max_notes_length": mod.MAX_USER_MEMORY_NOTES_LENGTH,
        }

    async def api_ai_memories(self, request):
        guild = await self.guild_for(request, section="ai-chat")
        return web.json_response(self._memories_payload(guild))

    async def api_ai_memory_save(self, request):
        guild = await self.guild_for(request, section="ai-chat", staff_read_only=True)
        cog = self.bot.get_cog("AIChat")
        if cog is None:
            raise ApiError(503, "The AI chat extension is not loaded.")

        data = await self.body(request)
        member_id = v_snowflake(data.get("member_id"), "Member")
        member = await self._member(guild, member_id)
        if member is None:
            raise ApiError(404, "That member isn't in this server.")
        if member.bot:
            raise ApiError(400, "Long-term memory can only be set for human members, not bots.")

        name = (data.get("name") or "").strip()
        notes = (data.get("notes") or "").strip()

        if not name and not notes:
            raise ApiError(400, "Enter a name or some notes to remember.")

        cog.save_user_memory(guild.id, member_id, name, notes)

        self.audit(request, guild, "ai.memory.save", f"member={member_id}")
        return web.json_response(self._memories_payload(guild))

    async def api_ai_memory_delete(self, request):
        guild = await self.guild_for(request, section="ai-chat", staff_read_only=True)
        cog = self.bot.get_cog("AIChat")
        if cog is None:
            raise ApiError(503, "The AI chat extension is not loaded.")

        member_id = v_snowflake(request.match_info["uid"], "Member")
        removed = cog.delete_user_memory(guild.id, member_id)
        if not removed:
            raise ApiError(404, "No long-term memory saved for that member.")

        self.audit(request, guild, "ai.memory.delete", f"member={member_id}")
        return web.json_response(self._memories_payload(guild))

    # ==============================================================
    # API: backups
    # ==============================================================

    def _backups(self, guild):
        interval = self.get_number(guild.id, "backup_interval", 0)
        row = self.db.execute("SELECT * FROM backup_history WHERE guild_id=?", (guild.id,)).fetchone()
        channel_id = self.get_config(guild.id, "log_backups")
        channel = guild.get_channel(int(channel_id)) if channel_id and str(channel_id).isdigit() else None
        last = row["last_backup"] if row else 0
        return {
            "interval": interval,
            "options": [{"label": k, "minutes": v} for k, v in self.ctx["BACKUP_INTERVALS"].items()],
            "channel": str(channel.id) if channel else None,
            "channels": self.channels_payload(guild),
            "last_backup": (datetime.fromtimestamp(last, tz=timezone.utc).isoformat() if last else None),
            "last_error": row["last_error"] if row else None,
            "history": self.audit_rows([guild.id], 15, "backup"),
            "includes": "Roles, categories, channels and permission overwrites.",
            "excludes": "Messages, attachments, members, integrations and webhooks.",
        }

    async def api_backups(self, request):
        guild = await self.guild_for(request, section="backups")
        return web.json_response(self._backups(guild))

    async def api_backups_save(self, request):
        guild = await self.guild_for(request, section="backups")
        data = await self.body(request)
        changes = []

        if "channel" in data:
            channel = self.text_channel(guild, data["channel"], "Backup log channel")
            if channel is not None and not channel.permissions_for(guild.me).attach_files:
                raise ApiError(400, f"I need Attach Files in #{channel.name}.")
            self.set_config(guild.id, "log_backups", channel.id if channel else "")
            changes.append("channel=" + (f"#{channel.name}" if channel else "none"))

        if "interval" in data:
            minutes = v_int(data["interval"], 0, 1440, "Interval")
            if minutes and minutes not in self.ctx["BACKUP_INTERVALS"].values():
                raise ApiError(400, "Choose one of the available backup intervals.")
            if minutes and not self.get_config(guild.id, "log_backups"):
                raise ApiError(400, "Select a backup log channel first.")
            self.set_config(guild.id, "backup_interval", minutes)
            changes.append(f"interval={minutes}m" if minutes else "interval=off")

        if not changes:
            raise ApiError(400, "Nothing to update.")
        self.audit(request, guild, "backup.settings", ", ".join(changes))
        return web.json_response(self._backups(guild))

    async def api_backups_run(self, request):
        guild = await self.guild_for(request, section="backups")
        try:
            filename, size = await self.ctx["perform_backup"](guild)
        except Exception as exc:
            log.exception("Dashboard backup failed.")
            self.db.execute("""
                INSERT INTO backup_history (guild_id, last_backup, last_error) VALUES (?, 0, ?)
                ON CONFLICT(guild_id) DO UPDATE SET last_error=excluded.last_error
            """, (guild.id, str(exc)[:1000]))
            self.db.commit()
            self.audit(request, guild, "backup.failed", str(exc)[:200])
            raise ApiError(400, f"Backup failed: {str(exc)[:300]}")
        self.audit(request, guild, "backup.manual", f"{filename} ({size / 1024:.1f} KB)")
        return web.json_response(self._backups(guild))

    # ==============================================================
    # API: leveling (uses commands/leveling.py directly)
    # ==============================================================

    def _leveling(self, guild):
        lv = self.leveling()
        cfg = lv.get_config(guild.id)

        with lv.connect_db() as d:
            excluded = [str(r["channel_id"]) for r in d.execute(
                "SELECT channel_id FROM level_channels WHERE guild_id=?", (guild.id,)).fetchall()]
            stats = d.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(xp),0) AS xp, COALESCE(MAX(level),0) AS top "
                "FROM levels WHERE guild_id=?", (guild.id,)).fetchone()
            top = d.execute(
                "SELECT user_id, xp, level FROM levels WHERE guild_id=? ORDER BY xp DESC LIMIT 10",
                (guild.id,)).fetchall()
            levels = d.execute("SELECT level, COUNT(*) AS n FROM levels WHERE guild_id=? GROUP BY level",
                               (guild.id,)).fetchall()
            board = lv.get_live_leaderboard(guild.id)

        buckets = {}
        for r in levels:
            start = (int(r["level"]) // 5) * 5
            buckets[start] = buckets.get(start, 0) + r["n"]

        collections = []
        for key, collection in lv.COLLECTIONS.items():
            mapping = lv.get_collection_roles(guild.id, key)
            collections.append({
                "key": key, "label": collection["label"],
                "levels": [{"level": level, "name": name,
                            "role": str(mapping[level]) if level in mapping else None,
                            "role_exists": level in mapping and guild.get_role(mapping[level]) is not None}
                           for level, name in collection["roles"].items()],
            })

        return {
            "config": {
                "enabled": bool(cfg["enabled"]), "xp_min": cfg["xp_min"], "xp_max": cfg["xp_max"],
                "cooldown": cfg["cooldown"],
                "announce_channel": str(cfg["announce_channel_id"]) if cfg["announce_channel_id"] else None,
                "show_personal_rank": bool(cfg["show_personal_rank"]),
            },
            "excluded": excluded,
            "leaderboard": {
                "channel": str(board["channel_id"]) if board else None,
                "limit": lv.LEADERBOARD_LIMIT,
            },
            "stats": {"tracked_members": stats["n"], "total_xp": stats["xp"], "highest_level": stats["top"],
                      "max_level": lv.MAX_LEVEL},
            "distribution": [{"label": f"{s}-{s + 4}", "count": buckets[s]} for s in sorted(buckets)],
            "top": [{"user": self.person(guild, r["user_id"]), "xp": r["xp"], "level": r["level"]} for r in top],
            "collections": collections,
            "channels": self.channels_payload(guild),
            "role_list": self.roles_payload(guild),
        }

    async def api_leveling(self, request):
        guild = await self.guild_for(request, section="leveling")
        return web.json_response(self._leveling(guild))

    async def api_leveling_config(self, request):
        guild = await self.guild_for(request, section="leveling")
        lv = self.leveling()
        data = await self.body(request)
        current = lv.get_config(guild.id)

        enabled = v_bool(data["enabled"], "Enabled") if "enabled" in data else bool(current["enabled"])
        xp_min = v_int(data["xp_min"], 1, 1000, "Minimum XP") if "xp_min" in data else current["xp_min"]
        xp_max = v_int(data["xp_max"], 1, 1000, "Maximum XP") if "xp_max" in data else current["xp_max"]
        cooldown = v_int(data["cooldown"], 0, 3600, "Cooldown") if "cooldown" in data else current["cooldown"]
        rank = (v_bool(data["show_personal_rank"], "Show personal rank")
                if "show_personal_rank" in data else bool(current["show_personal_rank"]))
        announce = current["announce_channel_id"]
        if "announce_channel" in data:
            channel = self.text_channel(guild, data["announce_channel"], "Announcement channel")
            announce = channel.id if channel else None

        if xp_min > xp_max:
            raise ApiError(400, "Minimum XP cannot be higher than maximum XP.")

        with lv.connect_db() as d:
            d.execute(
                "UPDATE level_config SET enabled=?, xp_min=?, xp_max=?, cooldown=?, "
                "announce_channel_id=?, show_personal_rank=? WHERE guild_id=?",
                (int(enabled), xp_min, xp_max, cooldown, announce, int(rank), guild.id))
            d.commit()

        self.audit(request, guild, "leveling.config",
                   f"enabled={enabled}, xp={xp_min}-{xp_max}, cooldown={cooldown}s, rank={rank}")
        return web.json_response(self._leveling(guild))

    async def api_leveling_excluded(self, request):
        guild = await self.guild_for(request, section="leveling")
        lv = self.leveling()
        data = await self.body(request)
        ids = data.get("channels")
        if not isinstance(ids, list) or len(ids) > 500:
            raise ApiError(400, "channels must be a list.")
        valid = {c.id for c in guild.text_channels}
        chosen = {v_snowflake(i, "Channel") for i in ids}
        if not chosen <= valid:
            raise ApiError(400, "Every excluded channel must be a text channel in this server.")

        with lv.connect_db() as d:
            d.execute("DELETE FROM level_channels WHERE guild_id=?", (guild.id,))
            d.executemany("INSERT INTO level_channels (guild_id, channel_id) VALUES (?, ?)",
                          [(guild.id, c) for c in chosen])
            d.commit()

        self.audit(request, guild, "leveling.excluded", f"{len(chosen)} excluded channel(s)")
        return web.json_response(self._leveling(guild))

    async def api_leveling_leaderboard(self, request):
        guild = await self.guild_for(request, section="leveling")
        lv = self.leveling()
        cog = self.bot.get_cog("Leveling")
        if cog is None:
            raise ApiError(503, "The leveling cog is not loaded.")
        data = await self.body(request)

        if data.get("channel") in (None, ""):
            had = await cog.disable_live_leaderboard(guild)
            self.audit(request, guild, "leveling.leaderboard", "disabled")
            message = "Live leaderboard disabled." if had else "No live leaderboard was configured."
        else:
            cid = v_snowflake(data["channel"], "Leaderboard channel")
            channel, error = await lv.resolve_guild_text_channel(guild, SimpleNamespace(id=cid))
            if error:
                raise ApiError(400, error)
            ok, message = await cog.configure_live_leaderboard(guild, channel)
            if not ok:
                raise ApiError(400, message)
            self.audit(request, guild, "leveling.leaderboard", f"#{channel.name}")

        payload = self._leveling(guild)
        payload["message"] = message
        return web.json_response(payload)

    async def api_leveling_role(self, request):
        guild = await self.guild_for(request, section="leveling")
        lv = self.leveling()
        data = await self.body(request)

        key = data.get("collection")
        if key not in lv.COLLECTIONS:
            raise ApiError(400, "Unknown role collection.")
        level = v_int(data.get("level"), 1, lv.MAX_LEVEL, "Level")
        if level not in lv.COLLECTIONS[key]["roles"]:
            raise ApiError(400, "That level has no reward slot in this collection.")

        if data.get("role") in (None, ""):
            lv.remove_collection_role_mapping(guild.id, key, level)
            self.audit(request, guild, "leveling.role", f"{key} level {level}: mapping removed")
            return web.json_response(self._leveling(guild))

        role = guild.get_role(v_snowflake(data["role"], "Role"))
        if role is None or role.is_default():
            raise ApiError(400, "Choose a valid role from this server.")
        if role.managed:
            raise ApiError(400, "Integration-managed roles cannot be level rewards.")
        if role >= guild.me.top_role:
            raise ApiError(400, "That role is above my highest role, so I could not assign it.")

        try:
            lv.save_collection_role(guild.id, key, level, role.id)
        except sqlite3.IntegrityError:
            raise ApiError(409, "That role is already used for another level in this collection.")

        self.audit(request, guild, "leveling.role", f"{key} level {level} -> {role.name}")
        return web.json_response(self._leveling(guild))

    async def api_leveling_generate(self, request):
        guild = await self.guild_for(request, section="leveling")
        lv = self.leveling()
        data = await self.body(request)
        key = data.get("collection")
        if key not in lv.COLLECTIONS:
            raise ApiError(400, "Unknown role collection.")
        ok, message = await lv.generate_collection(guild, key)
        self.audit(request, guild, "leveling.generate", f"{key}: {'ok' if ok else 'failed'}")
        if not ok:
            raise ApiError(400, message)
        payload = self._leveling(guild)
        payload["message"] = message
        return web.json_response(payload)

    async def api_leveling_members(self, request):
        guild = await self.guild_for(request, section="leveling")
        lv = self.leveling()
        query = request.query.get("q", "").strip().lower()[:50]
        if not query:
            return web.json_response({"members": []})

        if query.isdigit():
            members = [m for m in (guild.get_member(int(query)),) if m]
        else:
            members = [m for m in guild.members if not m.bot and
                       (query in m.display_name.lower() or query in m.name.lower())][:8]

        results = []
        for member in members:
            data = lv.get_user(guild.id, member.id)
            level, current, needed = lv.calculate_level(int(data["xp"]))
            with lv.connect_db() as d:
                rank = d.execute("SELECT COUNT(*) + 1 AS r FROM levels WHERE guild_id=? AND xp>?",
                                 (guild.id, int(data["xp"]))).fetchone()["r"]
            results.append({"user": self.person(guild, member.id), "xp": int(data["xp"]), "level": level,
                            "progress": current, "needed": needed, "rank": rank})
        return web.json_response({"members": results})

    # ==============================================================
    # API: economy (uses commands/economy.py directly - read-only on the
    # catalog/odds, which are code-defined constants; the dashboard only
    # ever touches the same economy_users / economy_inventory rows the
    # slash commands already read and write, through the same helpers).
    # ==============================================================

    def _economy(self, guild):
        eco = self.economy()

        with eco.connect_db() as d:
            stats = d.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(wallet),0) AS wallet, COALESCE(SUM(bank),0) AS bank "
                "FROM economy_users WHERE guild_id=?", (guild.id,)).fetchone()
            top = d.execute(
                "SELECT user_id, wallet, bank, (wallet + bank) AS net FROM economy_users "
                "WHERE guild_id=? ORDER BY net DESC LIMIT 10", (guild.id,)).fetchall()
            items = d.execute(
                "SELECT item_key, COALESCE(SUM(quantity),0) AS n FROM economy_inventory "
                "WHERE guild_id=? GROUP BY item_key", (guild.id,)).fetchall()

        owned = {r["item_key"]: r["n"] for r in items}
        catalog = [
            {"key": key, "name": it["name"], "emoji": it["emoji"], "price": it["price"],
             "description": it["description"], "owned": owned.get(key, 0)}
            for key, it in eco.SHOP_ITEMS.items()
        ]

        return {
            "stats": {
                "accounts": stats["n"], "total_wallet": stats["wallet"], "total_bank": stats["bank"],
                "total_circulation": stats["wallet"] + stats["bank"],
                "starting_wallet": eco.STARTING_WALLET,
            },
            "rewards": {
                "daily_min": eco.DAILY_MIN, "daily_max": eco.DAILY_MAX,
                "daily_cooldown_hours": eco.DAILY_COOLDOWN / 3600,
                "work_min": eco.WORK_MIN, "work_max": eco.WORK_MAX,
                "work_cooldown_hours": eco.WORK_COOLDOWN / 3600,
            },
            "top": [{"user": self.person(guild, r["user_id"]), "wallet": r["wallet"], "bank": r["bank"],
                     "net": r["net"]} for r in top],
            "catalog": catalog,
        }

    async def api_economy(self, request):
        guild = await self.guild_for(request, section="economy")
        return web.json_response(self._economy(guild))

    async def api_economy_members(self, request):
        guild = await self.guild_for(request, section="economy")
        eco = self.economy()
        query = request.query.get("q", "").strip().lower()[:50]
        if not query:
            return web.json_response({"members": []})

        if query.isdigit():
            members = [m for m in (guild.get_member(int(query)),) if m]
        else:
            members = [m for m in guild.members if not m.bot and
                       (query in m.display_name.lower() or query in m.name.lower())][:8]

        results = []
        with eco.connect_db() as d:
            for member in members:
                row = eco.get_account(d, guild.id, member.id)
                rank = d.execute(
                    "SELECT COUNT(*) + 1 AS r FROM economy_users WHERE guild_id=? AND (wallet + bank) > ?",
                    (guild.id, row["wallet"] + row["bank"])).fetchone()["r"]
                results.append({"user": self.person(guild, member.id), "wallet": row["wallet"],
                                "bank": row["bank"], "net": row["wallet"] + row["bank"], "rank": rank})
            d.commit()
        return web.json_response({"members": results})

    async def api_economy_adjust(self, request):
        guild = await self.guild_for(request, admin_only=True, section="economy")
        eco = self.economy()
        data = await self.body(request)

        uid = v_snowflake(data.get("member"), "Member")
        member = guild.get_member(uid)
        if member is None or member.bot:
            raise ApiError(400, "Choose a real member of this server.")

        account = (data.get("account") or "wallet").strip().lower()
        if account not in ("wallet", "bank"):
            raise ApiError(400, "Account must be 'wallet' or 'bank'.")

        amount = data.get("amount")
        try:
            amount = int(amount)
        except (TypeError, ValueError):
            raise ApiError(400, "Amount must be a whole number.")
        if amount == 0:
            raise ApiError(400, "Amount can't be zero.")
        if abs(amount) > 1_000_000_000:
            raise ApiError(400, "That amount is too large.")

        with eco.connect_db() as d:
            if amount > 0:
                (eco.add_wallet if account == "wallet" else eco.add_bank)(d, guild.id, uid, amount)
            else:
                ok = (eco.try_deduct_wallet if account == "wallet" else eco.try_deduct_bank)(
                    d, guild.id, uid, -amount)
                if not ok:
                    raise ApiError(400, f"{member.display_name} doesn't have enough in their {account} for that.")
            d.commit()

        self.audit(request, guild, "economy.adjust",
                   f"{member.display_name}: {account} {'+' if amount > 0 else ''}{amount}")
        payload = self._economy(guild)
        payload["message"] = f"Adjusted {member.display_name}'s {account} by {amount:+,}."
        return web.json_response(payload)

    async def api_economy_reset(self, request):
        guild = await self.guild_for(request, admin_only=True, section="economy")
        eco = self.economy()
        data = await self.body(request)
        uid = v_snowflake(data.get("member"), "Member")
        member = guild.get_member(uid)
        if member is None or member.bot:
            raise ApiError(400, "Choose a real member of this server.")

        with eco.connect_db() as d:
            d.execute(
                "UPDATE economy_users SET wallet=?, bank=0, last_daily=0, last_work=0 "
                "WHERE guild_id=? AND user_id=?",
                (eco.STARTING_WALLET, guild.id, uid))
            if d.execute("SELECT changes()").fetchone()[0] == 0:
                eco.ensure_account(d, guild.id, uid)
            d.execute("DELETE FROM economy_inventory WHERE guild_id=? AND user_id=?", (guild.id, uid))
            d.commit()

        self.audit(request, guild, "economy.reset", f"{member.display_name}: account reset")
        payload = self._economy(guild)
        payload["message"] = f"Reset {member.display_name}'s economy account."
        return web.json_response(payload)

    # ==============================================================
    # API: reaction roles (uses commands/reaction_roles.py directly)
    # ==============================================================

    def _reaction_roles(self, guild):
        rr = self.reaction_roles()
        entries = []

        for r in rr.list_entries(guild.id):
            role = guild.get_role(r["role_id"])
            channel = guild.get_channel(r["channel_id"])
            entries.append({
                "id": r["id"],
                "channel_id": str(r["channel_id"]),
                "channel_name": channel.name if channel else None,
                "channel_missing": channel is None,
                "message_id": str(r["message_id"]),
                "message_link": f"https://discord.com/channels/{guild.id}/{r['channel_id']}/{r['message_id']}",
                "emoji": {
                    "type": r["emoji_type"], "raw": r["emoji_raw"], "name": r["emoji_name"],
                    "id": r["emoji_id"],
                    "url": (f"https://cdn.discordapp.com/emojis/{r['emoji_id']}.png"
                            if r["emoji_type"] == "custom" and r["emoji_id"] else None),
                },
                "role_id": str(r["role_id"]), "role_name": r["role_name"],
                "role_exists": role is not None,
                "role_color": (f"#{role.color.value:06x}" if role and role.color.value else None),
                "created_at": r["created_at"],
            })

        groups = {}
        for en in entries:
            groups.setdefault(en["message_id"], []).append(en)

        return {
            "entries": entries,
            "groups": [{"message_id": mid, "entries": ens} for mid, ens in groups.items()],
            "channels": self.channels_payload(guild),
            "roles": self.roles_payload(guild),
            "guild_emojis": [
                {"id": str(e.id), "name": e.name, "animated": e.animated, "raw": str(e), "url": str(e.url)}
                for e in sorted(guild.emojis, key=lambda x: x.name.lower()) if e.is_usable()
            ],
        }

    async def api_reaction_roles(self, request):
        guild = await self.guild_for(request, section="reaction-roles")
        return web.json_response(self._reaction_roles(guild))

    async def api_reaction_roles_create_role(self, request):
        guild = await self.guild_for(request, section="reaction-roles")
        data = await self.body(request)
        name = (data.get("name") or "").strip()

        if not name:
            raise ApiError(400, "Role name is required.")
        if len(name) > 100:
            raise ApiError(400, "Role name must be 100 characters or fewer.")

        me = guild.me
        if me is None or not me.guild_permissions.manage_roles:
            raise ApiError(400, "I need the Manage Roles permission in this server.")

        try:
            role = await guild.create_role(
                name=name,
                reason=f"Reaction role created via dashboard by {request['sess']['user']['name']}",
            )
        except discord.Forbidden:
            raise ApiError(400, "Discord denied role creation. Check my permissions and role position.")
        except discord.HTTPException as exc:
            raise ApiError(400, f"Role creation failed: {exc}")

        self.audit(request, guild, "reaction_roles.role_create", f"{role.name} ({role.id})")

        payload = self._reaction_roles(guild)
        payload["created_role"] = {"id": str(role.id), "name": role.name}
        return web.json_response(payload)

    async def api_reaction_roles_publish(self, request):
        guild = await self.guild_for(request, section="reaction-roles")
        rr = self.reaction_roles()
        data = await self.body(request)

        channel = self.text_channel(guild, data.get("channel_id"), "Channel")
        if channel is None:
            raise ApiError(400, "Choose a channel to send the message in.")

        if not channel.permissions_for(guild.me).add_reactions:
            raise ApiError(400, f"I need Add Reactions in #{channel.name}.")

        # Accept either the legacy single-pair shape ({role_id, role_name,
        # emoji}) or a new multi-pair shape ({pairs: [{role_id, role_name,
        # emoji}, ...]}) so one message can offer several roles at once.
        raw_pairs = data.get("pairs")
        if raw_pairs is None:
            raw_pairs = [{
                "role_id": data.get("role_id"),
                "role_name": data.get("role_name"),
                "emoji": data.get("emoji"),
            }]

        if not isinstance(raw_pairs, list) or not raw_pairs:
            raise ApiError(400, "Add at least one role and emoji.")
        if len(raw_pairs) > 20:
            raise ApiError(400, "That's too many roles for one message (20 max).")

        pairs = []
        seen_emoji = set()
        seen_role = set()

        for item in raw_pairs:
            if not isinstance(item, dict):
                raise ApiError(400, "Invalid role entry.")

            role_id = v_snowflake(item.get("role_id"), "Role")
            role = guild.get_role(role_id)

            if role is None:
                raise ApiError(400, "One of those roles no longer exists. Pick it again.")
            if role.is_default() or role.managed:
                raise ApiError(400, f"{role.name} cannot be used for reaction roles.")
            if role >= guild.me.top_role:
                raise ApiError(
                    400,
                    f"{role.name} is above my highest role, so I could not assign it. "
                    "Move my role higher in Server Settings → Roles."
                )
            if role.id in seen_role:
                raise ApiError(400, f"{role.name} is used more than once - each role needs its own emoji.")
            seen_role.add(role.id)

            role_name = (item.get("role_name") or role.name).strip()[:100] or role.name

            try:
                parsed = rr.parse_emoji(item.get("emoji"), guild)
            except rr.ReactionRoleError as exc:
                raise ApiError(400, str(exc))

            key = rr.emoji_key(parsed)
            if key in seen_emoji:
                raise ApiError(400, f"{parsed['display']} is used more than once - each role needs its own emoji.")
            seen_emoji.add(key)

            pairs.append((role, role_name, parsed))

        try:
            message = await rr.send_multi_message(channel, pairs)
        except discord.Forbidden:
            raise ApiError(400, f"I need Send Messages, Embed Links and Add Reactions in #{channel.name}.")
        except discord.HTTPException as exc:
            raise ApiError(400, f"Could not publish the message: {exc}")

        rr.save_entries(guild.id, channel.id, message.id, pairs, request["sess"]["user"]["id"])

        summary = ", ".join(f"{parsed['raw']} -> {role.name}" for role, _rn, parsed in pairs)
        self.audit(request, guild, "reaction_roles.publish", f"#{channel.name}: {summary}")
        return web.json_response(self._reaction_roles(guild))

    async def api_reaction_roles_rename(self, request):
        guild = await self.guild_for(request, section="reaction-roles")
        rr = self.reaction_roles()
        rid = v_int(request.match_info["rid"], 1, 2 ** 63 - 1, "Entry")
        entry = rr.get_entry(rid, guild.id)

        if entry is None:
            raise ApiError(404, "Reaction role not found.")

        data = await self.body(request)
        name = (data.get("role_name") or "").strip()

        if not name:
            raise ApiError(400, "Role name is required.")
        if len(name) > 100:
            raise ApiError(400, "Role name must be 100 characters or fewer.")

        role = guild.get_role(entry["role_id"])

        if role is None:
            raise ApiError(400, "The Discord role no longer exists.")
        if role >= guild.me.top_role:
            raise ApiError(400, "That role is above my highest role, so I can't rename it.")

        try:
            await role.edit(
                name=name,
                reason=f"Reaction role renamed via dashboard by {request['sess']['user']['name']}",
            )
        except discord.Forbidden:
            raise ApiError(400, "Discord denied renaming that role.")
        except discord.HTTPException as exc:
            raise ApiError(400, f"Could not rename role: {exc}")

        rr.rename_entry(rid, guild.id, name)
        self.audit(request, guild, "reaction_roles.rename", f"#{rid}: role renamed to {name}")
        return web.json_response(self._reaction_roles(guild))

    async def api_reaction_roles_delete(self, request):
        guild = await self.guild_for(request, section="reaction-roles")
        rr = self.reaction_roles()
        rid = v_int(request.match_info["rid"], 1, 2 ** 63 - 1, "Entry")
        entry = rr.get_entry(rid, guild.id)

        if entry is None:
            raise ApiError(404, "Reaction role not found.")

        data = await self.body(request)
        delete_role = v_bool(data.get("delete_role", False), "Delete role")

        channel = guild.get_channel(entry["channel_id"])
        if channel is not None:
            try:
                partial = channel.get_partial_message(entry["message_id"])
                if entry["emoji_type"] == "custom" and entry["emoji_id"]:
                    emoji = discord.PartialEmoji(name=entry["emoji_name"], id=int(entry["emoji_id"]))
                else:
                    emoji = entry["emoji_raw"]
                await partial.remove_reaction(emoji, guild.me)
            except discord.HTTPException:
                pass  # message or reaction already gone - not fatal

        deleted_role_name = None
        if delete_role:
            role = guild.get_role(entry["role_id"])
            if role is not None:
                try:
                    await role.delete(
                        reason=f"Reaction role deleted via dashboard by {request['sess']['user']['name']}"
                    )
                    deleted_role_name = role.name
                except discord.Forbidden:
                    raise ApiError(400, "Discord denied deleting that role.")
                except discord.HTTPException as exc:
                    raise ApiError(400, f"Could not delete role: {exc}")

        rr.delete_entry(rid, guild.id)

        detail = f"#{rid}: {entry['role_name']}"
        if deleted_role_name:
            detail += f" (role {deleted_role_name} also deleted)"
        self.audit(request, guild, "reaction_roles.delete", detail)

        return web.json_response(self._reaction_roles(guild))

    # ==============================================================
    # API: welcome system & autorole (uses commands/welcome.py directly)
    # ==============================================================

    def _welcome(self, guild):
        wc = self.welcome()
        config = wc.get_config(guild.id)

        channel = guild.get_channel(config["welcome_channel_id"]) if config["welcome_channel_id"] else None
        role = guild.get_role(config["autorole_id"]) if config["autorole_id"] else None

        return {
            "welcome_enabled": bool(config["welcome_enabled"]),
            "welcome_channel": str(config["welcome_channel_id"]) if config["welcome_channel_id"] else None,
            "welcome_channel_missing": config["welcome_channel_id"] is not None and channel is None,
            "welcome_message": config["welcome_message"] or wc.DEFAULT_MESSAGE,
            "default_message": wc.DEFAULT_MESSAGE,
            "autorole_enabled": bool(config["autorole_enabled"]),
            "autorole": str(config["autorole_id"]) if config["autorole_id"] else None,
            "autorole_missing": config["autorole_id"] is not None and role is None,
            "preview": (
                wc.render_message(config["welcome_message"] or wc.DEFAULT_MESSAGE, guild.me)
                if guild.me else None
            ),
            "channels": self.channels_payload(guild),
            "roles": self.roles_payload(guild),
        }

    async def api_welcome(self, request):
        guild = await self.guild_for(request, section="welcome")
        return web.json_response(self._welcome(guild))

    async def api_welcome_config(self, request):
        guild = await self.guild_for(request, section="welcome")
        wc = self.welcome()
        data = await self.body(request)
        current = wc.get_config(guild.id)

        fields = {}

        if "welcome_enabled" in data:
            fields["welcome_enabled"] = int(v_bool(data["welcome_enabled"], "Welcome system enabled"))

        if "welcome_channel" in data:
            channel = self.text_channel(guild, data["welcome_channel"], "Welcome channel")
            fields["welcome_channel_id"] = channel.id if channel else None

        if "welcome_message" in data:
            fields["welcome_message"] = wc.validate_message(data["welcome_message"])

        if "autorole_enabled" in data:
            fields["autorole_enabled"] = int(v_bool(data["autorole_enabled"], "AutoRole enabled"))

        if "autorole" in data:
            if data["autorole"] in (None, ""):
                fields["autorole_id"] = None
            else:
                role = guild.get_role(v_snowflake(data["autorole"], "AutoRole"))
                if role is None or role.is_default():
                    raise ApiError(400, "Choose a valid role from this server.")
                if role.managed:
                    raise ApiError(400, "Integration-managed roles can't be used as the AutoRole.")
                if guild.me and role >= guild.me.top_role:
                    raise ApiError(400, "That role is above my highest role, so I could not assign it.")
                fields["autorole_id"] = role.id

        # Guard against enabling a system with nothing configured for it yet,
        # so the dashboard's "Save Changes" can't silently leave it inert.
        welcome_on = fields.get("welcome_enabled", current["welcome_enabled"])
        channel_id = fields.get("welcome_channel_id", current["welcome_channel_id"])
        if welcome_on and not channel_id:
            raise ApiError(400, "Choose a welcome channel before enabling the welcome system.")

        autorole_on = fields.get("autorole_enabled", current["autorole_enabled"])
        role_id = fields.get("autorole_id", current["autorole_id"])
        if autorole_on and not role_id:
            raise ApiError(400, "Choose a role before enabling AutoRole.")

        if fields:
            wc.save_config(guild.id, **fields)

        self.audit(
            request, guild, "welcome.config",
            f"welcome={bool(welcome_on)} channel={channel_id}, autorole={bool(autorole_on)} role={role_id}",
        )
        return web.json_response(self._welcome(guild))

    # ==============================================================
    # API: CAPTCHA Verification (uses commands/verify.py directly - same
    # tables and the same run_setup()/run_disable()/run_reset() helpers
    # /verify setup|disable|reset call, so a change made from the
    # dashboard and a change made from the slash command can never drift
    # out of sync with each other).
    # ==============================================================

    def _verify(self, guild):
        vf = self.verify()
        config = vf.get_config(guild.id)

        unverified_role = (
            guild.get_role(config["unverified_role_id"])
            if config and config["unverified_role_id"] else None
        )
        verified_role = (
            guild.get_role(config["verified_role_id"])
            if config and config["verified_role_id"] else None
        )
        channel = (
            guild.get_channel(config["channel_id"])
            if config and config["channel_id"] else None
        )

        return {
            "configured": bool(config),
            "enabled": bool(config["enabled"]) if config else False,
            "unverified_role": str(config["unverified_role_id"]) if config and config["unverified_role_id"] else None,
            "unverified_role_missing": bool(config) and config["unverified_role_id"] is not None and unverified_role is None,
            "verified_role": str(config["verified_role_id"]) if config and config["verified_role_id"] else None,
            "verified_role_missing": bool(config) and config["verified_role_id"] is not None and verified_role is None,
            "channel": str(config["channel_id"]) if config and config["channel_id"] else None,
            "channel_missing": bool(config) and config["channel_id"] is not None and channel is None,
            "max_attempts": config["max_attempts"] if config else vf.DEFAULT_MAX_ATTEMPTS,
            "timeout_seconds": config["timeout_seconds"] if config else vf.DEFAULT_TIMEOUT_SECONDS,
            "verified_count": vf.count_verified(guild.id),
            "panel_url": (
                f"https://discord.com/channels/{guild.id}/{config['channel_id']}/{config['panel_message_id']}"
                if config and config["channel_id"] and config["panel_message_id"] else None
            ),
            "channels": self.channels_payload(guild),
            "roles": self.roles_payload(guild),
        }

    def _verify_role(self, guild, value, label):
        """Resolves an optional role field from the dashboard: None/""
        means "let the backend create or reuse one automatically",
        matching the slash command's optional role parameters."""
        if value in (None, ""):
            return None
        role = guild.get_role(v_snowflake(value, label))
        if role is None or role.is_default():
            raise ApiError(400, f"Choose a valid role from this server for {label}.")
        if role.managed:
            raise ApiError(400, f"Integration-managed roles can't be used as {label}.")
        return role

    async def api_verify(self, request):
        guild = await self.guild_for(request, section="verify")
        return web.json_response(self._verify(guild))

    async def api_verify_setup(self, request):
        guild = await self.guild_for(request, admin_only=True, section="verify")
        vf = self.verify()
        data = await self.body(request)

        channel = self.text_channel(guild, data.get("channel"), "Verification channel")
        unverified_role = self._verify_role(guild, data.get("unverified_role"), "the Unverified role")
        verified_role = self._verify_role(guild, data.get("verified_role"), "the Verified role")

        max_attempts = None
        if data.get("max_attempts") not in (None, ""):
            max_attempts = v_int(data["max_attempts"], 1, 10, "Max attempts")

        timeout_seconds = None
        if data.get("timeout_seconds") not in (None, ""):
            timeout_seconds = v_int(data["timeout_seconds"], 10, 3600, "Timeout")

        restrict_existing_members = v_bool(
            data.get("restrict_existing_members", False), "Restrict existing members"
        )

        result = await vf.run_setup(
            self.bot, guild,
            channel=channel, unverified_role=unverified_role, verified_role=verified_role,
            max_attempts=max_attempts, timeout_seconds=timeout_seconds,
            restrict_existing_members=restrict_existing_members,
        )

        if not result["ok"]:
            raise ApiError(400, result["error"])

        audit_detail = (
            f"unverified={result['unverified_role'].name}, verified={result['verified_role'].name}, "
            f"channel=#{result['channel'].name}, max_attempts={result['max_attempts']}, "
            f"timeout={result['timeout_seconds']}s"
        )
        if result["existing_members"]:
            em = result["existing_members"]
            audit_detail += f", existing_members: +{em['added']} unverified ({em['skipped']} skipped, {em['failures']} failed)"
        self.audit(request, guild, "verify.setup", audit_detail)

        payload = self._verify(guild)
        message = (
            "Verification is set up."
            if not result["failures"] else
            f"Verification is set up, but {result['failures']} channel(s) couldn't be locked down automatically."
        )
        if result["existing_members"]:
            em = result["existing_members"]
            message += f" Gave Unverified to {em['added']} existing member(s)."
            if em["failures"]:
                message += f" {em['failures']} couldn't be updated."
        payload["message"] = message
        return web.json_response(payload)

    async def api_verify_config(self, request):
        """Lightweight settings-only update (max attempts / timeout) that
        does NOT touch roles, channels or the panel - for that, use
        api_verify_setup (/verify setup)."""
        guild = await self.guild_for(request, admin_only=True, section="verify")
        vf = self.verify()
        data = await self.body(request)

        if not vf.get_config(guild.id):
            raise ApiError(400, "Run setup before changing settings.")

        fields = {}
        if "max_attempts" in data:
            fields["max_attempts"] = v_int(data["max_attempts"], 1, 10, "Max attempts")
        if "timeout_seconds" in data:
            fields["timeout_seconds"] = v_int(data["timeout_seconds"], 10, 3600, "Timeout")

        if fields:
            vf.save_config(guild.id, **fields)
            self.audit(request, guild, "verify.config", ", ".join(f"{k}={v}" for k, v in fields.items()))

        return web.json_response(self._verify(guild))

    async def api_verify_disable(self, request):
        guild = await self.guild_for(request, admin_only=True, section="verify")
        vf = self.verify()

        result = await vf.run_disable(self.bot, guild)

        if not result["already_disabled"]:
            self.audit(request, guild, "verify.disable", f"failures={result['failures']}")

        payload = self._verify(guild)
        payload["message"] = (
            "Verification was already disabled." if result["already_disabled"]
            else "Verification has been disabled."
        )
        return web.json_response(payload)

    async def api_verify_members_search(self, request):
        guild = await self.guild_for(request, section="verify")
        vf = self.verify()
        query = request.query.get("q", "").strip().lower()[:50]
        if not query:
            return web.json_response({"members": []})

        if query.isdigit():
            members = [m for m in (guild.get_member(int(query)),) if m]
        else:
            members = [
                m for m in guild.members if not m.bot and
                (query in m.display_name.lower() or query in m.name.lower())
            ][:8]

        config = vf.get_config(guild.id)
        verified_role = guild.get_role(config["verified_role_id"]) if config and config["verified_role_id"] else None
        unverified_role = guild.get_role(config["unverified_role_id"]) if config and config["unverified_role_id"] else None

        results = []
        for member in members:
            results.append({
                "user": self.person(guild, member.id),
                "verified": bool(verified_role and verified_role in member.roles),
                "unverified": bool(unverified_role and unverified_role in member.roles),
            })
        return web.json_response({"members": results})

    async def api_verify_reset(self, request):
        guild = await self.guild_for(request, admin_only=True, section="verify")
        vf = self.verify()
        data = await self.body(request)

        uid = v_snowflake(data.get("member"), "Member")
        member = guild.get_member(uid)
        if member is None:
            raise ApiError(400, "Choose a real member of this server.")

        result = await vf.run_reset(guild, member)

        if not result["ok"]:
            raise ApiError(400, result["error"])

        detail = f" ({', '.join(result['changed'])})" if result["changed"] else ""
        self.audit(request, guild, "verify.reset", f"{member.display_name}{detail}")

        payload = self._verify(guild)
        payload["message"] = f"Verification reset for {member.display_name}{detail}."
        return web.json_response(payload)

    # ==============================================================
    # API: Honeypot (dashboard-only; see dashboard/security_dashboard.py)
    # ==============================================================

    def _honeypot(self, guild):
        config = secdash.hp_get_config(guild.id)
        history = secdash.hp_history(guild.id, limit=100)

        return {
            "enabled": bool(config and config["enabled"]),
            "honeypot_channel": str(config["honeypot_channel_id"]) if config and config["honeypot_channel_id"] else None,
            "log_channel": str(config["log_channel_id"]) if config and config["log_channel_id"] else None,
            "total_detections": secdash.hp_detection_count(guild.id),
            "history": [
                {
                    "id": r["id"], "user": self.person(guild, r["user_id"]),
                    "username": r["username"], "interaction_type": r["interaction_type"],
                    "at": r["detected_at"],
                }
                for r in history
            ],
            "channels": self.channels_payload(guild),
        }

    async def api_honeypot(self, request):
        guild = await self.guild_for(request, section="honeypot")
        return web.json_response(self._honeypot(guild))

    async def api_honeypot_save(self, request):
        """Enable/disable the honeypot and/or choose its log channel. Enabling
        for the first time (with no honeypot channel yet) creates the honeypot
        channel and posts one of the 20 notice variants into it."""
        guild = await self.guild_for(request, admin_only=True, section="honeypot")
        data = await self.body(request)

        config = secdash.hp_get_config(guild.id)
        changes = []

        if "log_channel" in data:
            channel = self.text_channel(guild, data["log_channel"], "Security log channel")
            secdash.hp_save_config(guild.id, log_channel_id=channel.id if channel else None)
            changes.append("log_channel=" + (f"#{channel.name}" if channel else "none"))
            config = secdash.hp_get_config(guild.id)

        if "enabled" in data:
            enabled = v_bool(data["enabled"], "Enabled")

            if enabled:
                honeypot_channel_id = config["honeypot_channel_id"] if config else None
                channel = guild.get_channel(honeypot_channel_id) if honeypot_channel_id else None

                if channel is None:
                    try:
                        channel = await secdash.ensure_honeypot_channel(guild)
                    except discord.Forbidden:
                        raise ApiError(400, "I need Manage Channels permission to create the honeypot channel.")
                    except discord.HTTPException as exc:
                        raise ApiError(400, f"Could not create the honeypot channel: {exc}")

                    title, body = secrets.choice(secdash.HONEYPOT_MESSAGES)
                    embed = discord.Embed(title=title, description=body, color=discord.Color.red())
                    embed.set_footer(text=secdash.BRAND)
                    try:
                        await channel.send(embed=embed)
                    except discord.HTTPException:
                        log.exception("Failed to post the honeypot notice message.")

                secdash.hp_save_config(guild.id, enabled=True, honeypot_channel_id=channel.id)
            else:
                secdash.hp_save_config(guild.id, enabled=False)

            changes.append(f"enabled={enabled}")

        if not changes:
            raise ApiError(400, "Nothing to update.")

        self.audit(request, guild, "honeypot.update", ", ".join(changes))
        return web.json_response(self._honeypot(guild))

    # ==============================================================
    # API: Quarantine & Appeals (dashboard-only; see
    # dashboard/security_dashboard.py)
    # ==============================================================

    def _quarantine_dashboard(self, guild):
        config = secdash.qd_get_config(guild.id)
        active = secdash.qd_active_members(guild.id)
        pending = secdash.qd_pending_appeals(guild.id)
        accepted = secdash.qd_appeals_by_status(guild.id, "accepted", limit=50)
        declined = secdash.qd_appeals_by_status(guild.id, "declined", limit=50)

        def appeal_payload(a):
            return {
                "id": a["id"], "user": self.person(guild, a["user_id"]),
                "username": a["username"], "quarantine_reason": a["quarantine_reason"],
                "explanation": a["explanation"], "status": a["status"],
                "created_at": a["created_at"],
                "decided_by": a["decided_by_name"], "decided_at": a["decided_at"],
            }

        return {
            "configured": bool(config and config["role_id"]),
            "role": str(config["role_id"]) if config and config["role_id"] else None,
            "quarantine_channel": str(config["quarantine_channel_id"]) if config and config["quarantine_channel_id"] else None,
            "appeal_channel": str(config["appeal_channel_id"]) if config and config["appeal_channel_id"] else None,
            "review_channel": str(config["review_channel_id"]) if config and config["review_channel_id"] else None,
            "active_members": [
                {
                    "user": self.person(guild, m["user_id"]), "reason": m["reason"],
                    "moderator": m["moderator_name"], "quarantined_at": m["quarantined_at"],
                }
                for m in active
            ],
            "pending_appeals": [appeal_payload(a) for a in pending],
            "accepted_appeals": [appeal_payload(a) for a in accepted],
            "declined_appeals": [appeal_payload(a) for a in declined],
            "channels": self.channels_payload(guild),
        }

    async def api_quarantine_dashboard(self, request):
        guild = await self.guild_for(request, section="quarantine-dashboard")
        return web.json_response(self._quarantine_dashboard(guild))

    async def api_quarantine_setup(self, request):
        """Creates (or reuses) the quarantine role + quarantine channel + appeal
        channel, and saves the admin-chosen existing review channel. Never
        creates the review channel - the admin must already have one."""
        guild = await self.guild_for(request, admin_only=True, section="quarantine-dashboard")
        data = await self.body(request)

        review_channel = self.text_channel(guild, data.get("review_channel"), "Appeal review channel")
        if review_channel is None:
            raise ApiError(400, "Choose an existing appeal review channel.")

        try:
            role = await secdash.ensure_quarantine_role(guild)
            quarantine_channel = await secdash.ensure_quarantine_channel(guild, role)
            appeal_channel = await secdash.ensure_appeal_channel(guild, role)
            await secdash.apply_quarantine_role_restrictions(guild, role, quarantine_channel, appeal_channel)
        except discord.Forbidden:
            raise ApiError(400, "I need Manage Roles and Manage Channels permission to set this up.")
        except discord.HTTPException as exc:
            raise ApiError(400, f"Discord returned an error during setup: {exc}")

        secdash.qd_save_config(
            guild.id, role_id=role.id, quarantine_channel_id=quarantine_channel.id,
            appeal_channel_id=appeal_channel.id, review_channel_id=review_channel.id
        )

        # Post (or leave in place) the persistent "Apply for Unquarantine" panel.
        has_panel = False
        try:
            async for message in appeal_channel.history(limit=30):
                if (message.author == self.bot.user and message.embeds
                        and message.embeds[0].title and "Unquarantine" in message.embeds[0].title):
                    has_panel = True
                    break
        except discord.HTTPException:
            pass

        if not has_panel:
            embed = discord.Embed(
                title="📝 Apply for Unquarantine",
                description=(
                    "If you believe you were quarantined in error, click the button "
                    "below to submit an appeal for staff review."
                ),
                color=discord.Color.orange(),
            )
            embed.set_footer(text=secdash.BRAND)
            try:
                await appeal_channel.send(embed=embed, view=secdash.AppealApplyView())
            except discord.HTTPException:
                log.exception("Failed to post the appeal panel.")

        self.audit(request, guild, "quarantine.setup",
                   f"role=#{role.name}, quarantine=#{quarantine_channel.name}, "
                   f"appeal=#{appeal_channel.name}, review=#{review_channel.name}")

        return web.json_response(self._quarantine_dashboard(guild))

    async def api_quarantine_members_search(self, request):
        guild = await self.guild_for(request, section="quarantine-dashboard")
        query = request.query.get("q", "").strip().lower()[:50]
        if not query:
            return web.json_response({"members": []})

        if query.isdigit():
            members = [m for m in (guild.get_member(int(query)),) if m]
        else:
            members = [m for m in guild.members if not m.bot and
                       (query in m.display_name.lower() or query in m.name.lower())][:8]

        results = []
        for member in members:
            record = secdash.qd_get_record(guild.id, member.id)
            results.append({
                "user": self.person(guild, member.id),
                "quarantined": bool(record),
                "reason": record["reason"] if record else None,
            })
        return web.json_response({"members": results})

    async def api_quarantine_add(self, request):
        guild = await self.guild_for(request, admin_only=True, section="quarantine-dashboard")
        data = await self.body(request)

        uid = v_snowflake(data.get("member"), "Member")
        member = guild.get_member(uid)
        if member is None or member.bot:
            raise ApiError(400, "Choose a real member of this server.")

        reason = (data.get("reason") or "Manual dashboard quarantine").strip()[:500]

        try:
            success, result = await secdash.quarantine_member(member, reason, request["sess"]["user"])
        except discord.HTTPException:
            success, result = False, "Discord rejected a role change. Check my role permissions."

        if not success:
            raise ApiError(400, result)

        config = secdash.qd_get_config(guild.id)
        q_channel = guild.get_channel(config["quarantine_channel_id"]) if config else None
        if q_channel:
            try:
                await q_channel.send(
                    f"{member.mention} has been quarantined.\n"
                    "You may submit an appeal using the button in the appeal channel."
                )
            except discord.HTTPException:
                pass

        self.audit(request, guild, "quarantine.add", f"{member.display_name}: {reason}")
        payload = self._quarantine_dashboard(guild)
        payload["message"] = f"{member.display_name} has been quarantined."
        return web.json_response(payload)

    async def api_quarantine_remove(self, request):
        """Manual unquarantine - no appeal required."""
        guild = await self.guild_for(request, admin_only=True, section="quarantine-dashboard")
        data = await self.body(request)
        uid = v_snowflake(data.get("member"), "Member")

        try:
            success, result = await secdash.restore_member(guild, uid, bot=self.bot)
        except discord.HTTPException:
            success, result = False, "Discord rejected a role change. Check my role permissions."

        if not success:
            raise ApiError(400, result)

        self.audit(request, guild, "quarantine.remove", f"user {uid}: manually released")
        payload = self._quarantine_dashboard(guild)
        payload["message"] = result
        return web.json_response(payload)

    # ==============================================================
    # API: commands
    # ==============================================================

    def _walk_slash(self, commands, prefix=""):
        for cmd in commands:
            if isinstance(cmd, app_commands.Group):
                yield from self._walk_slash(cmd.commands, f"{prefix}{cmd.name} ")
            else:
                yield prefix, cmd

    def _category(self, cmd, top):
        declared = (getattr(cmd, "extras", None) or {}).get("category")
        if isinstance(declared, str) and declared.strip():
            return declared.strip()[:40]
        module = getattr(getattr(cmd, "callback", None), "__module__", "") or ""
        if module.startswith("commands."):
            stem = module.split(".", 1)[1]
            return MODULE_CATEGORIES.get(stem, stem.replace("_", " ").title())
        return CORE_CATEGORIES.get(top, "Other")

    def _collect_commands(self):
        out = []
        for prefix, cmd in self._walk_slash(self.bot.tree.get_commands()):
            top = cmd.name if not prefix else prefix.split()[0]
            category = self._category(cmd, top)
            perms = cmd.default_permissions
            params = getattr(cmd, "parameters", [])
            is_slash = hasattr(cmd, "parameters")  # context-menu commands have no parameters
            out.append({
                "kind": "slash" if is_slash else "context",
                "name": f"/{prefix}{cmd.name}" if is_slash else cmd.name,
                "description": getattr(cmd, "description", "") or "",
                "usage": f"/{prefix}{cmd.name} " + " ".join(
                    f"<{p.name}>" if p.required else f"[{p.name}]" for p in params),
                "category": category, "available": True,
                "requires": [n.replace("_", " ").title() for n, v in perms if v] if perms else [],
                "guild_only": bool(getattr(cmd, "guild_only", False)),
                "configure": CONFIG_PAGES.get(top) or
                             ("leveling" if category == "Leveling" else "economy" if category == "Economy" else None),
            })
        for cmd in self.bot.walk_commands():
            category = self._category(cmd, cmd.qualified_name.split()[0])
            if category in ("Economy", "Fun"):
                # Economy's commands are all hybrid_command, and Fun's
                # (truthordare, uwu/unuwu/uwustatus/uwucompliment/
                # uwutranslate) each have a matching app_commands.command -
                # every one of them is already listed above (with its "/")
                # via the slash tree walk, so skip the duplicate plain-
                # prefix entry instead of listing it twice.
                continue
            out.append({
                "kind": "prefix", "name": cmd.qualified_name, "description": cmd.short_doc or cmd.help or "",
                "usage": f"{cmd.qualified_name} {cmd.signature}".strip(),
                "aliases": list(cmd.aliases), "category": category,
                "available": bool(cmd.enabled and not cmd.hidden), "requires": [], "guild_only": False,
                "configure": "leveling" if category == "Leveling" else "economy" if category == "Economy" else None,
            })
        out.sort(key=lambda c: (c["category"], c["kind"], c["name"]))
        return out

    # ==============================================================
    # API: Owner Only
    # Every method here calls require_bot_owner() first. This is a real
    # backend check (bot.is_owner), not just a hidden UI section - a
    # request from anyone else gets a 403 regardless of what the
    # frontend renders.
    # ==============================================================

    def _muchupdate_cog(self):
        return self.bot.get_cog("MuchUpdate")

    def _data_centre_cog(self):
        return self.bot.get_cog("DataCentre")

    async def api_owner_overview(self, request):
        await self.require_bot_owner(request)
        bot = self.bot

        proc = {}
        if _PROCESS:
            try:
                with _PROCESS.oneshot():
                    mem = _PROCESS.memory_info()
                    proc = {
                        "cpu_percent": _PROCESS.cpu_percent(interval=0.1),
                        "memory_mb": round(mem.rss / (1024 * 1024), 1),
                        "threads": _PROCESS.num_threads(),
                    }
            except Exception:
                log.debug("Could not read process stats.", exc_info=True)

        system = {}
        if psutil:
            try:
                system = {
                    "cpu_percent": psutil.cpu_percent(interval=0.1),
                    "ram_percent": psutil.virtual_memory().percent,
                    "ram_used_mb": round(psutil.virtual_memory().used / (1024 * 1024), 1),
                    "ram_total_mb": round(psutil.virtual_memory().total / (1024 * 1024), 1),
                }
            except Exception:
                log.debug("Could not read system stats.", exc_info=True)

        db_size = None
        try:
            db_path = Path(os.getenv("BOT_DB_PATH", "bot_data.sqlite3"))
            if db_path.exists():
                db_size = round(db_path.stat().st_size / 1024, 1)
        except Exception:
            pass

        mu = self._muchupdate_cog()
        dc = self._data_centre_cog()

        return web.json_response({
            "owner_commands": len(self._owner_only_commands()),
            "process": proc,
            "system": system,
            "metrics_available": psutil is not None,
            "uptime_seconds": round(time.time() - BOOT_TIME),
            "bot_latency_ms": round(bot.latency * 1000) if bot.latency else None,
            "guild_count": len(bot.guilds),
            "database_kb": db_size,
            "python": sys.version.split()[0],
            "much_update": {
                "configured": bool(mu and mu.get_saved_channel()),
            },
            "data_centre": {
                "configured": bool(dc and dc.centre),
                "health": dc.health["status"] if dc else "unavailable",
            },
        })

    def _owner_only_commands(self):
        """Every command whose originating commands/<module>.py is entirely
        owner-only (see OWNER_ONLY_MODULES). Resolved straight from the
        live app_commands tree / prefix command registry - the same
        callback objects _collect_commands() walks - so this can never
        drift from what _collect_commands() actually reports, and never
        invents or duplicates a command.
        """
        owner_cmds = []

        for prefix, cmd in self._walk_slash(self.bot.tree.get_commands()):
            module = getattr(getattr(cmd, "callback", None), "__module__", "") or ""
            stem = module.rsplit(".", 1)[-1] if module.startswith("commands.") else None
            if stem not in OWNER_ONLY_MODULES:
                continue
            top = cmd.name if not prefix else prefix.split()[0]
            params = getattr(cmd, "parameters", [])
            is_slash = hasattr(cmd, "parameters")
            owner_cmds.append({
                "kind": "slash" if is_slash else "context",
                "name": f"/{prefix}{cmd.name}" if is_slash else cmd.name,
                "description": getattr(cmd, "description", "") or "",
                "usage": f"/{prefix}{cmd.name} " + " ".join(
                    f"<{p.name}>" if p.required else f"[{p.name}]" for p in params),
                "category": self._category(cmd, top), "available": True,
                "module": stem,
            })

        for cmd in self.bot.walk_commands():
            module = getattr(getattr(cmd, "callback", None), "__module__", "") or ""
            stem = module.rsplit(".", 1)[-1] if module.startswith("commands.") else None
            if stem not in OWNER_ONLY_MODULES:
                continue
            owner_cmds.append({
                "kind": "prefix", "name": cmd.qualified_name, "description": cmd.short_doc or cmd.help or "",
                "usage": f"{cmd.qualified_name} {cmd.signature}".strip(),
                "aliases": list(cmd.aliases), "category": self._category(cmd, cmd.qualified_name.split()[0]),
                "available": bool(cmd.enabled and not cmd.hidden), "module": stem,
            })

        owner_cmds.sort(key=lambda c: (c["category"], c["kind"], c["name"]))
        return owner_cmds

    async def api_owner_commands(self, request):
        """Every command belonging to an extension that is entirely
        owner-only (see OWNER_ONLY_MODULES), with its live description and
        settings surface. Nothing here is invented: this reuses the exact
        same command introspection api_commands uses."""
        await self.require_bot_owner(request)
        owner_cmds = self._owner_only_commands()
        return web.json_response({"commands": owner_cmds, "total": len(owner_cmds)})

    async def api_owner_muchupdate(self, request):
        await self.require_bot_owner(request)
        cog = self._muchupdate_cog()
        if cog is None:
            raise ApiError(503, "The MuchUpdate extension is not loaded.")

        channel = cog.get_saved_channel()
        saved_guild = channel.guild if channel else None

        # Offer every guild the bot is in so the owner can pick where to
        # auto-create the "Much" category/channel. The channel list is for
        # whichever guild is requested via ?guild=, defaulting to the one
        # already saved (or the first guild) so the picker is never empty.
        guilds = [{"id": str(g.id), "name": g.name} for g in sorted(self.bot.guilds, key=lambda g: g.name)]

        requested = request.query.get("guild", "").strip()
        if requested.isdigit():
            channel_guild = self.bot.get_guild(int(requested))
        else:
            channel_guild = saved_guild or (self.bot.guilds[0] if self.bot.guilds else None)

        channels = self.channels_payload(channel_guild) if channel_guild else []

        return web.json_response({
            "channel": {"id": str(channel.id), "name": channel.name} if channel else None,
            "guild": {"id": str(saved_guild.id), "name": saved_guild.name} if saved_guild else None,
            "guilds": guilds,
            "channels": channels,
            "channels_guild": {"id": str(channel_guild.id), "name": channel_guild.name} if channel_guild else None,
            "category_name": "Much",
            "default_channel_name": "much-update",
        })

    async def api_owner_muchupdate_save(self, request):
        """Manually point MuchUpdate at an existing text channel (must
        already be a TextChannel in a guild the bot can see)."""
        await self.require_bot_owner(request)
        cog = self._muchupdate_cog()
        if cog is None:
            raise ApiError(503, "The MuchUpdate extension is not loaded.")

        data = await self.body(request)
        gid = v_snowflake(data.get("guild"), "Server")
        guild = self.bot.get_guild(gid)
        if guild is None:
            raise ApiError(404, "Vexor is not in that server.")

        channel = self.text_channel(guild, data.get("channel"), "Update channel", need_send=True)
        if channel is None:
            raise ApiError(400, "Pick a text channel.")

        cog.save_channel(channel)
        log.info("Dashboard (owner): MuchUpdate channel set to #%s in %s.", channel.name, guild.name)

        return web.json_response({
            "channel": {"id": str(channel.id), "name": channel.name},
            "guild": {"id": str(guild.id), "name": guild.name},
        })

    async def api_owner_muchupdate_setup(self, request):
        """Auto-creates the 'Much' category + #much-update channel in the
        chosen guild (find-or-create, never duplicates), and saves it as
        the configured update channel."""
        await self.require_bot_owner(request)
        cog = self._muchupdate_cog()
        if cog is None:
            raise ApiError(503, "The MuchUpdate extension is not loaded.")

        data = await self.body(request)
        gid = v_snowflake(data.get("guild"), "Server")
        guild = self.bot.get_guild(gid)
        if guild is None:
            raise ApiError(404, "Vexor is not in that server.")

        if not guild.me.guild_permissions.manage_channels:
            raise ApiError(400, "I need the Manage Channels permission in that server.")
        if not guild.me.guild_permissions.manage_roles:
            raise ApiError(400, "I need the Manage Roles permission in that server "
                                 "(used to make the channel read-only for everyone).")

        try:
            channel = await cog.ensure_much_channel(guild)
        except discord.Forbidden:
            raise ApiError(400, "I don't have permission to create channels in that server.")
        except discord.HTTPException as exc:
            raise ApiError(502, f"Discord rejected the request: {exc.text or exc}")

        cog.save_channel(channel)
        log.info("Dashboard (owner): MuchUpdate auto-setup created/linked #%s in %s.", channel.name, guild.name)

        return web.json_response({
            "channel": {"id": str(channel.id), "name": channel.name},
            "guild": {"id": str(guild.id), "name": guild.name},
        })

    def _server_network(self):
        guilds = []
        for g in self.bot.guilds:
            guilds.append({
                "id": str(g.id), "name": g.name,
                "icon": g.icon.replace(size=128, format="png").url if g.icon else None,
                "members": g.member_count or 0,
            })
        guilds.sort(key=lambda x: (-x["members"], x["name"].lower()))
        digest = hashlib.sha1("|".join(
            f"{x['id']}:{x['name']}:{x['icon']}:{x['members']}" for x in guilds).encode()).hexdigest()[:12]
        invite = None
        if self.client_id:
            invite = "https://discord.com/oauth2/authorize?" + urlencode({
                "client_id": self.client_id, "scope": "bot applications.commands", "permissions": 8})
        return {
            "guilds": guilds,
            "total_servers": len(guilds),
            "total_members": sum(x["members"] for x in guilds),
            "invite": invite,
            "version": f"{self.network_rev}-{digest}",
            "updated_at": iso_now(),
        }

    async def api_owner_servers(self, request):
        """Every server the bot is in, straight from the live gateway cache (bot.guilds)."""
        await self.require_bot_owner(request)
        return web.json_response(self._server_network())

    async def api_owner_server_join(self, request):
        """Owner only: a link to open one server. If the owner is already a member it opens the
        server directly; otherwise the bot creates a short-lived single-use invite."""
        await self.require_bot_owner(request)
        guild = self.bot.get_guild(v_snowflake(request.match_info["gid"], "Server"))
        if guild is None:
            raise ApiError(404, "The bot is no longer in that server.")

        uid = request["sess"]["user"]["id"]
        if guild.get_member(uid) is not None:
            return web.json_response({"url": f"https://discord.com/channels/{guild.id}", "member": True})

        me = guild.me
        channel = None
        if me is not None:
            candidates = ([guild.system_channel, guild.rules_channel] + list(guild.text_channels)
                          + list(guild.voice_channels))
            for c in candidates:
                if c is not None and c.permissions_for(me).create_instant_invite:
                    channel = c
                    break
        if channel is None:
            # Can't create one: fall back to an existing, still-valid invite if the bot may list them.
            if me is not None and me.guild_permissions.manage_guild:
                try:
                    for inv in await guild.invites():
                        if not inv.revoked and not inv.temporary and (inv.max_uses in (0, None) or inv.uses < inv.max_uses):
                            return web.json_response({"url": inv.url, "member": False})
                except discord.HTTPException:
                    pass
            raise ApiError(400, f"I can't make an invite for {guild.name}: I need the Create Invite permission "
                                "(or Manage Server) in that server, and it doesn't have it.")
        try:
            invite = await channel.create_invite(
                max_age=600, max_uses=1, unique=True,
                reason=f"Dashboard owner join link for {request['sess']['user']['name']}")
        except discord.Forbidden:
            raise ApiError(400, "Discord denied creating an invite in that server.")
        except discord.HTTPException as exc:
            raise ApiError(502, f"Discord rejected the request: {exc.text or exc}")

        log.info("Dashboard (owner): %s created a join invite for %s (%s).",
                 request["sess"]["user"]["name"], guild.name, guild.id)
        return web.json_response({"url": invite.url, "member": False})

    async def api_owner_server_ai(self, request):
        """Owner Only: view any server's AI chatbot settings (personality
        preset, custom instructions, formality/humor/length/style,
        channels, memory length, name trigger) regardless of whether the
        bot owner is an admin - or even a member - of that server.

        Gated by require_bot_owner() (bot.is_owner, the real bot-owner
        check), not by guild_for()'s Administrator/staff check, which is
        what every other /guilds/{gid}/ai route still uses. This never
        changes what counts as an admin in a guild; it's a separate,
        owner-only path that sits beside it."""
        await self.require_bot_owner(request)
        guild = await self.owner_guild_for(request)
        return web.json_response(self._ai(guild))

    async def api_owner_server_ai_save(self, request):
        """Owner Only: change any server's AI personality/settings, same
        fields and validation as api_ai_save, but reachable without being
        that server's admin - only the real bot owner can call this."""
        await self.require_bot_owner(request)
        guild = await self.owner_guild_for(request)
        result = await self._apply_ai_settings(request, guild)
        self.audit(request, guild, "owner.ai.settings", result["changes"])
        return web.json_response(result["payload"])

    async def api_owner_servers_list(self, request):
        """Owner Only: minimal {id, name} list of every server the bot is
        in, for the server picker on the owner AI-personality page."""
        await self.require_bot_owner(request)
        guilds = [{"id": str(g.id), "name": g.name} for g in sorted(self.bot.guilds, key=lambda g: g.name.lower())]
        return web.json_response({"guilds": guilds})

    async def api_owner_verify_audit(self, request):
        """Owner Only: every server where verification (commands/verify.py)
        is currently enabled, regardless of whether the bot owner is an
        admin - or even a member - of that server. This exists so the
        owner can see at a glance everywhere a server's own Manage
        Server admins have turned it on (via /verify setup or the
        per-server dashboard Setup card), since that's a per-server
        permission entirely separate from bot ownership."""
        await self.require_bot_owner(request)
        vf = self.verify()

        servers = []
        for row in vf.list_enabled_guilds():
            guild = self.bot.get_guild(row["guild_id"])

            unverified_role = guild.get_role(row["unverified_role_id"]) if guild and row["unverified_role_id"] else None
            verified_role = guild.get_role(row["verified_role_id"]) if guild and row["verified_role_id"] else None
            channel = guild.get_channel(row["channel_id"]) if guild and row["channel_id"] else None

            servers.append({
                "id": str(row["guild_id"]),
                "name": guild.name if guild else None,
                "icon": guild.icon.replace(size=64, format="png").url if guild and guild.icon else None,
                "members": guild.member_count if guild else None,
                "bot_present": guild is not None,
                "unverified_role": unverified_role.name if unverified_role else None,
                "unverified_role_missing": bool(row["unverified_role_id"]) and unverified_role is None,
                "verified_role": verified_role.name if verified_role else None,
                "verified_role_missing": bool(row["verified_role_id"]) and verified_role is None,
                "channel": channel.name if channel else None,
                "channel_missing": bool(row["channel_id"]) and channel is None,
                "verified_count": vf.count_verified(row["guild_id"]),
                "max_attempts": row["max_attempts"],
                "timeout_seconds": row["timeout_seconds"],
                "updated_at": row["updated_at"],
            })

        servers.sort(key=lambda s: (s["name"] or "~unknown").lower())
        return web.json_response({"servers": servers, "total": len(servers)})

    async def api_owner_verify_disable(self, request):
        """Owner Only: force-disable verification in any server straight
        from the audit list, without needing to be that server's admin -
        for the "I didn't do this, turn it off" case."""
        await self.require_bot_owner(request)
        vf = self.verify()

        guild = self.bot.get_guild(v_snowflake(request.match_info["gid"], "Server"))
        if guild is None:
            raise ApiError(404, "The bot is no longer in that server.")

        result = await vf.run_disable(self.bot, guild)
        self.audit(request, guild, "owner.verify.disable", f"failures={result['failures']}")

        return web.json_response({
            "ok": True,
            "already_disabled": result["already_disabled"],
            "failures": result["failures"],
        })

    async def api_owner_message(self, request):
        """Owner Only: send a message as the bot to any channel, in any
        server the bot is in - no slash command needed. Same shape as the
        MuchUpdate owner endpoint: lists every guild, plus the channels of
        whichever one is selected via ?guild=."""
        await self.require_bot_owner(request)

        guilds = [{"id": str(g.id), "name": g.name} for g in sorted(self.bot.guilds, key=lambda g: g.name)]

        requested = request.query.get("guild", "").strip()
        if requested.isdigit():
            guild = self.bot.get_guild(int(requested))
        else:
            guild = self.bot.guilds[0] if self.bot.guilds else None

        channels = self.channels_payload(guild) if guild else []

        return web.json_response({
            "guilds": guilds,
            "channels": channels,
            "channels_guild": {"id": str(guild.id), "name": guild.name} if guild else None,
        })

    async def api_owner_message_send(self, request):
        await self.require_bot_owner(request)
        data = await self.body(request)

        gid = v_snowflake(data.get("guild"), "Server")
        guild = self.bot.get_guild(gid)
        if guild is None:
            raise ApiError(404, "Vexor is not in that server.")

        channel = self.text_channel(guild, data.get("channel_id"), "Channel", need_send=False)
        if channel is None:
            raise ApiError(400, "Choose a channel to send the message in.")

        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages):
            raise ApiError(400, f"I need View Channel and Send Messages in #{channel.name}.")

        content = (data.get("content") or "").strip()
        title = (data.get("title") or "").strip()[:256]

        if not content:
            raise ApiError(400, "Write a message first.")
        if len(content) > 4096:
            raise ApiError(400, "That message is too long.")

        if not perms.embed_links:
            raise ApiError(400, f"I need Embed Links in #{channel.name} to send a message.")

        allowed_mentions = discord.AllowedMentions(everyone=False, roles=True, users=True)
        send_kwargs: dict = {"allowed_mentions": allowed_mentions}

        bot_user = self.bot.user
        embed = discord.Embed(
            description=content,
            color=discord.Color.from_rgb(220, 35, 55),
            timestamp=datetime.now(timezone.utc),
        )
        if title:
            embed.title = title
        if bot_user:
            embed.set_author(name=bot_user.name, icon_url=bot_user.display_avatar.url)
        embed.set_footer(text="Vexor")
        send_kwargs["embed"] = embed

        try:
            message = await channel.send(**send_kwargs)
        except discord.Forbidden:
            raise ApiError(400, f"I need Send Messages in #{channel.name}.")
        except discord.HTTPException as exc:
            raise ApiError(400, f"Discord rejected the message: {exc.text or exc}")

        log.info("Dashboard (owner): %s sent a message to #%s in %s.",
                  request["sess"]["user"]["name"], channel.name, guild.name)

        return web.json_response({
            "guild": {"id": str(guild.id), "name": guild.name},
            "channel": {"id": str(channel.id), "name": channel.name},
            "message_id": str(message.id),
        })

    async def api_owner_datacentre(self, request):
        await self.require_bot_owner(request)
        dc = self._data_centre_cog()
        if dc is None:
            raise ApiError(503, "The Data Centre extension is not loaded.")

        from commands.data_centre import local_db_report, HEALTH, INTERVAL_MINUTES, DISCORD_CHANNEL_HARD_CAP

        report = await asyncio.to_thread(local_db_report)
        emoji, label = HEALTH.get(dc.health["status"], HEALTH["starting"])
        centre = dc.centre

        guilds = [{"id": str(g.id), "name": g.name} for g in sorted(self.bot.guilds, key=lambda g: g.name)]

        overflow_centres = []
        for gid in dc.overflow_centre_ids():
            g = self.bot.get_guild(gid)
            overflow_centres.append({
                "id": str(gid),
                "name": g.name if g else None,
                "in_server": g is not None,
                "channels_used": len(g.channels) if g else None,
                "channels_cap": DISCORD_CHANNEL_HARD_CAP,
                "full": (not dc.centre_has_room(g)) if g else None,
            })

        fresh = []
        for gid in dc.sections:
            info = dc.info.get(str(gid))
            if info:
                g = self.bot.get_guild(gid)
                fresh.append({
                    "guild_id": str(gid),
                    "guild": g.name if g else str(gid),
                    "at": datetime.fromtimestamp(info["at"], tz=timezone.utc).isoformat(),
                    "rows": info.get("rows"),
                })
        fresh.sort(key=lambda x: x["at"], reverse=True)

        return web.json_response({
            "health": {"status": dc.health["status"], "emoji": emoji, "label": label, "detail": dc.health["detail"]},
            "centre": {"id": str(centre.id), "name": centre.name} if centre else None,
            "interval_minutes": INTERVAL_MINUTES,
            "last_cycle_at": (datetime.fromtimestamp(dc.health["last_cycle_at"], tz=timezone.utc).isoformat()
                               if dc.health["last_cycle_at"] else None),
            "last_ok_at": (datetime.fromtimestamp(dc.health["last_ok_at"], tz=timezone.utc).isoformat()
                            if dc.health["last_ok_at"] else None),
            "next_at": (datetime.fromtimestamp(dc.health["next_at"], tz=timezone.utc).isoformat()
                        if dc.health["next_at"] else None),
            "last_duration": dc.health["duration"],
            "tracked_guilds": len(dc.sections),
            "guilds": guilds,
            "overflow_centres": overflow_centres,
            "databases": [
                {
                    "name": name,
                    "exists": info["exists"],
                    "problem": info.get("problem"),
                    "size_kb": round(info["size"] / 1024, 1) if info.get("size") else None,
                    "tables": info.get("tables"),
                }
                for name, info in report.items()
            ],
            "snapshots": fresh[:20],
        })

    async def api_owner_datacentre_setup(self, request):
        """Owner only: make the chosen server the Vexor data centre.
        This is the dashboard replacement for the removed /set data centre
        slash command - same validation, same cog.bootstrap() call, same
        architecture (one category per server, global-data section,
        restore-before-first-sync). Nothing about how the data centre
        itself works has changed, only how this one action is triggered."""
        await self.require_bot_owner(request)
        dc = self._data_centre_cog()
        if dc is None:
            raise ApiError(503, "The Data Centre extension is not loaded.")

        from commands.data_centre import REQUIRED_CENTRE_PERMS

        data = await self.body(request)
        gid = v_snowflake(data.get("guild"), "Server")
        guild = self.bot.get_guild(gid)
        if guild is None:
            raise ApiError(404, "Vexor is not in that server.")

        # The centre stores EVERY server's data, so only a server the bot
        # owner controls may become one - identical check to the removed
        # slash command, just re-run against the real bot.is_owner here.
        if (
            not await self.bot.is_owner(discord.Object(id=guild.owner_id))
            and os.getenv("DATA_CENTRE_ALLOW_FOREIGN_OWNER", "") != "1"
        ):
            raise ApiError(
                400,
                "For security, the data centre must be a server owned by the bot owner, "
                "because it holds every server's data."
            )

        missing = [
            p.replace("_", " ").title()
            for p in REQUIRED_CENTRE_PERMS
            if not getattr(guild.me.guild_permissions, p, False)
        ]
        if missing:
            raise ApiError(400, "I need these permissions in that server first: " + ", ".join(missing))

        if dc.lock.locked():
            raise ApiError(409, "A data centre sync is running right now. Try again in a minute.")

        async with dc.lock:
            report = await dc.bootstrap(guild)
            dc.record_result(report["sync"])

        log.info("Dashboard (owner): set the data centre to %s (%s).", guild.name, guild.id)

        build, restore, sync = report["build"], report["restore"], report["sync"]
        return web.json_response({
            "guild": {"id": str(guild.id), "name": guild.name},
            "build": build,
            "restore": restore,
            "sync": sync,
        })

    async def api_owner_datacentre_overflow_add(self, request):
        """Owner only: register a server as an overflow data centre. Used
        only once the active server(s) fill up - no channels are created
        here, that happens lazily, the same way a brand-new tracked
        server's section is normally created."""
        await self.require_bot_owner(request)
        dc = self._data_centre_cog()
        if dc is None:
            raise ApiError(503, "The Data Centre extension is not loaded.")

        from commands.data_centre import REQUIRED_CENTRE_PERMS, save_state

        data = await self.body(request)
        gid = v_snowflake(data.get("guild"), "Server")
        guild = self.bot.get_guild(gid)
        if guild is None:
            raise ApiError(404, "Vexor is not in that server.")

        if gid == dc.centre_id or gid in dc.overflow_centre_ids():
            raise ApiError(400, "That server is already registered as a data centre server.")

        if (
            not await self.bot.is_owner(discord.Object(id=guild.owner_id))
            and os.getenv("DATA_CENTRE_ALLOW_FOREIGN_OWNER", "") != "1"
        ):
            raise ApiError(
                400,
                "For security, a data centre server must be owned by the bot owner, "
                "because it holds every server's data."
            )

        missing = [
            p.replace("_", " ").title()
            for p in REQUIRED_CENTRE_PERMS
            if not getattr(guild.me.guild_permissions, p, False)
        ]
        if missing:
            raise ApiError(400, "I need these permissions in that server first: " + ", ".join(missing))

        dc.set_overflow_centre_ids(dc.overflow_centre_ids() + [gid])
        await asyncio.to_thread(save_state, dc.state)

        log.info("Dashboard (owner): added %s (%s) as an overflow data centre server.", guild.name, guild.id)

        return web.json_response({"ok": True, "guild": {"id": str(guild.id), "name": guild.name}})

    async def api_owner_datacentre_overflow_remove(self, request):
        """Owner only: de-register an overflow server. This only stops NEW
        sections from being created there - any section it already holds
        is left exactly where it is; nothing is deleted or moved."""
        await self.require_bot_owner(request)
        dc = self._data_centre_cog()
        if dc is None:
            raise ApiError(503, "The Data Centre extension is not loaded.")

        from commands.data_centre import save_state

        gid = v_snowflake(request.match_info["gid"], "Server")
        ids = dc.overflow_centre_ids()
        if gid not in ids:
            raise ApiError(404, "That server isn't registered as an overflow data centre.")

        dc.set_overflow_centre_ids([i for i in ids if i != gid])
        await asyncio.to_thread(save_state, dc.state)

        log.info("Dashboard (owner): removed overflow data centre server %s.", gid)

        return web.json_response({"ok": True})

    async def api_owner_datacentre_sync(self, request):
        """Force a sync right now - the exact same path /datacentre sync
        uses, just triggered from the dashboard."""
        await self.require_bot_owner(request)
        dc = self._data_centre_cog()
        if dc is None:
            raise ApiError(503, "The Data Centre extension is not loaded.")
        if dc.centre is None:
            raise ApiError(400, "No data centre server is configured yet. Set one up on this page first.")
        if dc.lock.locked():
            raise ApiError(409, "A sync is already running.")

        async with dc.lock:
            result = await dc.sync_all(locked=True)
        dc.record_result(result)

        log.info("Dashboard (owner): forced a Data Centre sync.")
        return web.json_response({"ok": not result.get("blocked"), "errors": result.get("errors", [])})

    # ==============================================================
    # (The old "AI Models" owner section - OpenRouter multi-model/
    # fallback management - has been removed as part of the OpenRouter
    # cleanup. The bot now talks to a single provider, Groq, configured
    # bot-wide via the GROQ_MODEL environment variable; see
    # commands/ai_chat.py. Per-server AI behaviour is now managed via
    # the AI Personality section of the AI Chat page instead.)
    # ==============================================================

    async def api_commands(self, request):
        commands = self._collect_commands()
        note = "Command usage counts are not tracked by the bot, so none are shown."
        failed = getattr(self.bot, "failed_extensions", ())
        if failed:
            note = ("These extensions failed to load, so their commands are unavailable: "
                    + ", ".join(failed) + ". Check the bot logs. " + note)
        counts = {}
        for c in commands:
            counts[c["category"]] = counts.get(c["category"], 0) + 1
        # `version` changes whenever a command is added, removed or edited, so the page can poll cheaply.
        digest = hashlib.sha1("\n".join(
            f"{c['kind']}|{c['name']}|{c['category']}|{c['description']}|{c['available']}" for c in commands
        ).encode()).hexdigest()[:12]
        return web.json_response({
            "commands": commands,
            "note": note,
            "total": len(commands),
            "slash": sum(1 for c in commands if c["kind"] == "slash"),
            "prefix": sum(1 for c in commands if c["kind"] == "prefix"),
            "categories": [{"name": n, "count": counts[n]} for n in sorted(counts)],
            "version": digest,
        })

    # ==============================================================
    # health
    # ==============================================================

    async def health(self, request):
        bot_name = str(self.bot.user) if self.bot.user else None
        guilds = len(self.bot.guilds)

        # Browsers get a small status page; Render's health checker and other
        # clients (which do not ask for HTML) keep getting JSON.
        if request.path == "/" and "text/html" in request.headers.get("Accept", ""):
            page = (
                "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width, initial-scale=1, viewport-fit=cover'>"
                "<meta name='theme-color' content='#0a0912'>"
                "<meta name='color-scheme' content='dark'>"
                "<title>Vexor</title>"
                "<style>"
                ":root{--bg:#0a0912;--card:#171429;--line:#27272a;--text:#f4f4f5;--muted:#a1a1aa;"
                "--red:#8b5cf6;--red2:#c084fc;--glow:rgba(139,92,246,.25);--ok:#4ade80;"
                "--ease:cubic-bezier(.2,.7,.2,1)}"
                "*{box-sizing:border-box}"
                "html,body{margin:0;height:100%}"
                "body{min-height:100vh;display:grid;place-items:center;overflow:hidden;position:relative;"
                "background:var(--bg);color:var(--text);font:16px/1.5 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;"
                "background-image:radial-gradient(900px 500px at 85% -10%,rgba(139,92,246,.14),transparent 60%),"
                "radial-gradient(700px 400px at -10% 110%,rgba(139,92,246,.08),transparent 60%);"
                "background-attachment:fixed;-webkit-font-smoothing:antialiased;"
                "animation:bgShift 16s ease-in-out infinite alternate}"
                "@keyframes bgShift{from{filter:hue-rotate(0deg) brightness(1)}to{filter:hue-rotate(-6deg) brightness(1.04)}}"
                ".particles{position:fixed;inset:0;z-index:0;pointer-events:none;overflow:hidden}"
                ".particles i{position:absolute;bottom:-10vh;border-radius:50%;display:block;"
                "background:radial-gradient(circle,rgba(139,92,246,.55),rgba(139,92,246,0) 70%);"
                "opacity:0;animation:floatUp linear infinite}"
                "@keyframes floatUp{0%{transform:translateY(0) translateX(0);opacity:0}"
                "8%{opacity:.7}92%{opacity:.5}100%{transform:translateY(-115vh) translateX(var(--dx,24px));opacity:0}}"
                ".particles i:nth-child(1){left:6%;width:10px;height:10px;animation-duration:17s;animation-delay:0s;--dx:30px}"
                ".particles i:nth-child(2){left:18%;width:6px;height:6px;animation-duration:13s;animation-delay:2s;--dx:-20px}"
                ".particles i:nth-child(3){left:32%;width:14px;height:14px;animation-duration:21s;animation-delay:1s;--dx:18px}"
                ".particles i:nth-child(4){left:48%;width:7px;height:7px;animation-duration:15s;animation-delay:4s;--dx:-28px}"
                ".particles i:nth-child(5){left:63%;width:11px;height:11px;animation-duration:19s;animation-delay:3s;--dx:22px}"
                ".particles i:nth-child(6){left:77%;width:8px;height:8px;animation-duration:14s;animation-delay:6s;--dx:-16px}"
                ".particles i:nth-child(7){left:88%;width:13px;height:13px;animation-duration:22s;animation-delay:5s;--dx:26px}"
                ".particles i:nth-child(8){left:95%;width:5px;height:5px;animation-duration:12s;animation-delay:1.5s;--dx:-24px}"
                ".wrap{position:relative;z-index:1;padding:20px;width:100%;display:grid;place-items:center}"
                ".card{position:relative;background:linear-gradient(180deg,rgba(255,255,255,.05),rgba(255,255,255,.015));"
                "backdrop-filter:blur(22px);-webkit-backdrop-filter:blur(22px);"
                "border:1px solid var(--line);border-radius:20px;padding:42px 32px 34px;"
                "max-width:380px;width:calc(100% - 32px);text-align:center;"
                "box-shadow:0 30px 80px rgba(0,0,0,.6),0 0 80px var(--glow);"
                "opacity:0;transform:translateY(14px) scale(.97);animation:cardIn .7s var(--ease) .1s forwards}"
                "@keyframes cardIn{to{opacity:1;transform:none}}"
                ".card::before{content:'';position:absolute;inset:-1px;border-radius:21px;padding:1px;pointer-events:none;"
                "background:conic-gradient(from 0deg,rgba(139,92,246,.65),rgba(139,92,246,0) 25%,rgba(139,92,246,0) 70%,rgba(139,92,246,.65));"
                "-webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);"
                "-webkit-mask-composite:xor;mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);"
                "mask-composite:exclude;animation:borderSpin 7s linear infinite}"
                "@keyframes borderSpin{to{transform:rotate(360deg)}}"
                ".avatar-wrap{position:relative;width:72px;height:72px;margin:0 auto 18px}"
                ".avatar-glow{position:absolute;inset:-16px;border-radius:50%;filter:blur(12px);"
                "background:radial-gradient(circle,rgba(139,92,246,.55),transparent 70%);"
                "animation:pulseGlow 2.6s ease-in-out infinite}"
                "@keyframes pulseGlow{0%,100%{opacity:.5;transform:scale(1)}50%{opacity:1;transform:scale(1.14)}}"
                ".avatar{position:relative;width:72px;height:72px;border-radius:20px;"
                "background:linear-gradient(135deg,var(--red2),#4c1d95);display:grid;place-items:center;"
                "font-weight:800;font-size:28px;box-shadow:0 10px 30px var(--glow)}"
                ".status-dot{position:absolute;right:-3px;bottom:-3px;width:18px;height:18px;border-radius:50%;"
                "background:var(--ok);border:3px solid var(--card);box-shadow:0 0 10px var(--ok);"
                "animation:pulseDot 2.2s ease-in-out infinite}"
                "@keyframes pulseDot{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.55;transform:scale(.82)}}"
                "h1{margin:0 0 10px;font-size:23px;letter-spacing:.2px}"
                ".pill{display:inline-flex;align-items:center;gap:7px;padding:4px 12px;border-radius:99px;"
                "background:rgba(74,222,128,.1);border:1px solid rgba(74,222,128,.3);color:var(--ok);"
                "font-size:12.5px;font-weight:700;letter-spacing:.2px}"
                ".pill i{width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 8px var(--ok);"
                "animation:pulseDot 2.2s ease-in-out infinite}"
                "p.botname{color:var(--muted);margin:14px 0 2px;font-size:14.5px}"
                "p.servers{color:var(--text);margin:0 0 26px;font-size:13.5px;color:var(--muted);"
                "font-variant-numeric:tabular-nums}"
                "p.servers b{color:var(--text);font-size:17px}"
                "a.btn{position:relative;overflow:hidden;display:inline-flex;align-items:center;gap:9px;"
                "padding:12px 24px;background:linear-gradient(135deg,var(--red2),var(--red));color:#fff;"
                "border-radius:11px;text-decoration:none;font-weight:700;font-size:14.5px;"
                "box-shadow:0 8px 24px var(--glow);-webkit-user-select:none;user-select:none;"
                "transition:transform .2s var(--ease),box-shadow .3s}"
                "a.btn svg{width:16px;height:16px;flex:none}"
                "a.btn:hover{transform:translateY(-2px);box-shadow:0 14px 36px rgba(139,92,246,.5)}"
                "a.btn:active{transform:translateY(0) scale(.96);transition-duration:.08s}"
                "a.btn::after{content:'';position:absolute;inset:0;pointer-events:none;transform:translateX(-120%);"
                "background:linear-gradient(105deg,transparent 35%,rgba(255,255,255,.25) 50%,transparent 65%);"
                "transition:transform .6s var(--ease)}"
                "@media(hover:hover){a.btn:hover::after{transform:translateX(120%)}}"
                "a.btn:focus-visible{outline:2px solid var(--red2);outline-offset:3px}"
                "@media(prefers-reduced-motion:reduce){"
                "*,*::before,*::after{animation-duration:.01ms!important;animation-iteration-count:1!important;"
                "transition-duration:.01ms!important}"
                ".particles{display:none}.card{opacity:1;transform:none}"
                "body{animation:none}}"
                "</style></head><body>"
                "<div class='particles' aria-hidden='true'>"
                "<i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i>"
                "</div>"
                "<div class='wrap'><div class='card'>"
                "<div class='avatar-wrap'><div class='avatar-glow'></div>"
                "<div class='avatar'>V</div><span class='status-dot'></span></div>"
                "<h1>Vexor</h1>"
                "<span class='pill'><i></i>Online</span>"
                f"<p class='botname'>{html.escape(bot_name or 'Starting up')}</p>"
                f"<p class='servers'><b id='sc' data-n='{guilds}'>0</b> server(s)</p>"
                "<a class='btn' href='/dashboard'>"
                "<svg viewBox='0 0 24 24' fill='currentColor' aria-hidden='true'>"
                "<path d='M20.317 4.3698a19.7913 19.7913 0 0 0-4.8851-1.5152.0741.0741 0 0 0-.0785.0371c-.211.3753"
                "-.4447.8648-.6083 1.2495-1.8447-.2762-3.68-.2762-5.4868 0-.1636-.3933-.4058-.8742-.6177-1.2495a.077"
                ".077 0 0 0-.0785-.037 19.7363 19.7363 0 0 0-4.8852 1.515.0699.0699 0 0 0-.0321.0277C.5334 9.0458"
                "-.319 13.5799.0992 18.0578a.0824.0824 0 0 0 .0312.0561c2.0528 1.5076 4.0413 2.4228 5.9929 3.0294a"
                ".0777.0777 0 0 0 .0842-.0276c.4616-.6304.8731-1.2952 1.226-1.9942a.076.076 0 0 0-.0416-.1057c"
                "-.6528-.2476-1.2743-.5495-1.8722-.8923a.077.077 0 0 1-.0076-.1277c.1258-.0943.2517-.1923.3718-"
                ".2914a.0743.0743 0 0 1 .0776-.0105c3.9278 1.7933 8.18 1.7933 12.0614 0a.0739.0739 0 0 1 .0785.0095"
                "c.1202.0991.246.1981.3728.2924a.077.077 0 0 1-.0066.1276 12.2986 12.2986 0 0 1-1.873.8914.0766"
                ".0766 0 0 0-.0407.1067c.3604.698.7719 1.3628 1.225 1.9932a.076.076 0 0 0 .0842.0286c1.961-.6067 "
                "3.9495-1.5219 6.0023-3.0294a.077.077 0 0 0 .0313-.0552c.5004-5.177-.8382-9.6739-3.5485-13.6604a"
                ".061.061 0 0 0-.0312-.0286zM8.02 15.3312c-1.1825 0-2.1569-1.0857-2.1569-2.419 0-1.3332.9555-"
                "2.4189 2.157-2.4189 1.2108 0 2.1757 1.0952 2.1568 2.419 0 1.3332-.9555 2.4189-2.1569 2.4189zm"
                "7.9748 0c-1.1825 0-2.1569-1.0857-2.1569-2.419 0-1.3332.9554-2.4189 2.1569-2.4189 1.2108 0 2.1757 "
                "1.0952 2.1568 2.419 0 1.3332-.946 2.4189-2.1568 2.4189Z'/></svg>"
                "Open Dashboard</a>"
                "</div></div>"
                "<script>"
                "(function(){"
                "var el=document.getElementById('sc');"
                "var target=parseInt(el.getAttribute('data-n'),10)||0;"
                "var reduce=window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches;"
                "if(reduce||!target){el.textContent=target;return}"
                "var start=null,dur=900;"
                "function step(ts){"
                "if(!start)start=ts;"
                "var p=Math.min((ts-start)/dur,1);"
                "el.textContent=Math.floor(p*target);"
                "if(p<1)requestAnimationFrame(step);else el.textContent=target;"
                "}"
                "requestAnimationFrame(step);"
                "})();"
                "</script>"
                "</body></html>"
            )
            return web.Response(text=page, content_type="text/html")

        # The "dashboard" key only exists when this code is the running web server,
        # so opening /health shows at a glance whether the dashboard is live.
        return web.json_response({
            "status": "online",
            "bot": bot_name,
            "guilds": guilds,
            "dashboard": {
                "running": True,
                "login_configured": not self.missing,
                "frontend_files_ok": not self.static_missing(),
            },
        })

    def build_app(self):
        # Default body-size cap is tiny on purpose (nothing but small JSON
        # settings payloads used to be posted here). The server-avatar
        # upload below needs to send a base64-encoded image (~1.37x the
        # raw file size), so the cap is raised just enough for that - the
        # handler itself still separately enforces MAX_AVATAR_BYTES on the
        # decoded image.
        app = web.Application(middlewares=[self.middleware], client_max_size=12 * 1024 * 1024)
        r = app.router
        r.add_get("/", self.health)
        r.add_get("/health", self.health)
        r.add_get("/healthz", self.health)

        r.add_get("/dashboard", self.page)
        r.add_get("/dashboard/", self.page)
        r.add_get("/dashboard/login", self.login)
        r.add_get("/dashboard/callback", self.callback)
        r.add_static("/dashboard/static", STATIC_DIR, follow_symlinks=False)

        g = API_PREFIX
        r.add_post(f"{g}/logout", self.logout)
        r.add_get(f"{g}/me", self.api_me)
        r.add_get(f"{g}/overview", self.api_overview)
        r.add_get(f"{g}/commands", self.api_commands)

        o = f"{g}/owner"
        r.add_get(f"{o}/overview", self.api_owner_overview)
        r.add_get(f"{o}/commands", self.api_owner_commands)
        r.add_get(f"{o}/servers", self.api_owner_servers)
        r.add_get(f"{o}/servers-list", self.api_owner_servers_list)
        r.add_get(f"{o}/verify", self.api_owner_verify_audit)
        r.add_post(f"{o}/verify/{{gid}}/disable", self.api_owner_verify_disable)
        r.add_post(f"{o}/servers/{{gid}}/invite", self.api_owner_server_join)
        r.add_get(f"{o}/servers/{{gid}}/ai", self.api_owner_server_ai)
        r.add_post(f"{o}/servers/{{gid}}/ai", self.api_owner_server_ai_save)
        r.add_get(f"{o}/muchupdate", self.api_owner_muchupdate)
        r.add_post(f"{o}/muchupdate", self.api_owner_muchupdate_save)
        r.add_post(f"{o}/muchupdate/setup", self.api_owner_muchupdate_setup)
        r.add_get(f"{o}/datacentre", self.api_owner_datacentre)
        r.add_post(f"{o}/datacentre/setup", self.api_owner_datacentre_setup)
        r.add_post(f"{o}/datacentre/overflow", self.api_owner_datacentre_overflow_add)
        r.add_delete(f"{o}/datacentre/overflow/{{gid}}", self.api_owner_datacentre_overflow_remove)
        r.add_post(f"{o}/datacentre/sync", self.api_owner_datacentre_sync)
        r.add_get(f"{o}/message", self.api_owner_message)
        r.add_post(f"{o}/message", self.api_owner_message_send)

        s = f"{g}/guilds/{{gid}}"
        r.add_get(s, self.api_guild)
        r.add_get(f"{s}/audit-log", self.api_audit_log)
        r.add_post(f"{s}/server/avatar", self.api_server_avatar)
        r.add_post(f"{s}/server/avatar/reset", self.api_server_avatar_reset)
        r.add_post(f"{s}/server/banner", self.api_server_banner)
        r.add_post(f"{s}/server/banner/reset", self.api_server_banner_reset)
        r.add_get(f"{s}/moderation", self.api_moderation)
        r.add_post(f"{s}/moderation", self.api_moderation_config)
        r.add_delete(f"{s}/warnings/{{wid}}", self.api_warning_delete)
        r.add_get(f"{s}/protection", self.api_protection)
        r.add_post(f"{s}/protection", self.api_protection_save)
        r.add_get(f"{s}/logging", self.api_logging)
        r.add_post(f"{s}/logging", self.api_logging_save)
        r.add_get(f"{s}/access", self.api_access)
        r.add_post(f"{s}/access", self.api_access_save)
        r.add_get(f"{s}/ai", self.api_ai)
        r.add_post(f"{s}/ai", self.api_ai_save)
        r.add_post(f"{s}/ai/reset-member", self.api_ai_reset_member)
        r.add_get(f"{s}/ai/relationships", self.api_ai_relationships)
        r.add_get(f"{s}/ai/relationships/search", self.api_ai_relationships_search)
        r.add_post(f"{s}/ai/relationships", self.api_ai_relationship_save)
        r.add_post(f"{s}/ai/relationships/{{uid}}/delete", self.api_ai_relationship_delete)
        r.add_get(f"{s}/ai/memories", self.api_ai_memories)
        r.add_post(f"{s}/ai/memories", self.api_ai_memory_save)
        r.add_post(f"{s}/ai/memories/{{uid}}/delete", self.api_ai_memory_delete)
        r.add_get(f"{s}/backups", self.api_backups)
        r.add_post(f"{s}/backups", self.api_backups_save)
        r.add_post(f"{s}/backups/run", self.api_backups_run)
        r.add_get(f"{s}/leveling", self.api_leveling)
        r.add_post(f"{s}/leveling/config", self.api_leveling_config)
        r.add_post(f"{s}/leveling/excluded", self.api_leveling_excluded)
        r.add_post(f"{s}/leveling/leaderboard", self.api_leveling_leaderboard)
        r.add_post(f"{s}/leveling/role", self.api_leveling_role)
        r.add_post(f"{s}/leveling/generate", self.api_leveling_generate)
        r.add_get(f"{s}/leveling/members", self.api_leveling_members)
        r.add_get(f"{s}/economy", self.api_economy)
        r.add_get(f"{s}/economy/members", self.api_economy_members)
        r.add_post(f"{s}/economy/adjust", self.api_economy_adjust)
        r.add_post(f"{s}/economy/reset", self.api_economy_reset)
        r.add_get(f"{s}/reaction-roles", self.api_reaction_roles)
        r.add_post(f"{s}/reaction-roles/create-role", self.api_reaction_roles_create_role)
        r.add_post(f"{s}/reaction-roles/publish", self.api_reaction_roles_publish)
        r.add_post(f"{s}/reaction-roles/{{rid}}/rename", self.api_reaction_roles_rename)
        r.add_post(f"{s}/reaction-roles/{{rid}}/delete", self.api_reaction_roles_delete)
        r.add_get(f"{s}/welcome", self.api_welcome)
        r.add_post(f"{s}/welcome/config", self.api_welcome_config)
        r.add_get(f"{s}/verify", self.api_verify)
        r.add_post(f"{s}/verify/setup", self.api_verify_setup)
        r.add_post(f"{s}/verify/config", self.api_verify_config)
        r.add_post(f"{s}/verify/disable", self.api_verify_disable)
        r.add_get(f"{s}/verify/members", self.api_verify_members_search)
        r.add_post(f"{s}/verify/reset", self.api_verify_reset)
        r.add_get(f"{s}/honeypot", self.api_honeypot)
        r.add_post(f"{s}/honeypot", self.api_honeypot_save)
        r.add_get(f"{s}/quarantine-dashboard", self.api_quarantine_dashboard)
        r.add_post(f"{s}/quarantine-dashboard/setup", self.api_quarantine_setup)
        r.add_get(f"{s}/quarantine-dashboard/members", self.api_quarantine_members_search)
        r.add_post(f"{s}/quarantine-dashboard/add", self.api_quarantine_add)
        r.add_post(f"{s}/quarantine-dashboard/remove", self.api_quarantine_remove)
        return app


async def start_dashboard(bot, ctx, port):
    """Start the web server (health check + dashboard) on the bot's event loop."""

    # ------------------------------------------------------------
    # Honeypot + Quarantine & Appeals (dashboard-only security module).
    # Lives in dashboard/security_dashboard.py, not commands/, so it is
    # never auto-loaded as a cog and never registers a slash/prefix
    # command. Initialized once here, alongside the dashboard itself.
    # ------------------------------------------------------------
    try:
        secdash.initialize_database()
        secdash.register_persistent_views(bot)

        if not getattr(bot, "_secdash_listener_added", False):
            async def _secdash_on_message(message, bot=bot):
                await secdash.handle_honeypot_message(bot, message)

            bot.add_listener(_secdash_on_message, "on_message")
            bot._secdash_listener_added = True

        log.info("Security dashboard module (honeypot + quarantine) initialized.")
    except Exception:
        log.exception("Failed to initialize the security dashboard module.")

    dash = Dashboard(bot, ctx)

    if dash.missing:
        log.warning("Dashboard login disabled. Missing environment variables: %s", ", ".join(dash.missing))

    log.info("Discord OAuth2 redirect URI in use (from DISCORD_REDIRECT_URI): %s",
             dash.redirect_uri or "NOT SET")

    missing_files = dash.static_missing()
    if missing_files:
        log.error("Dashboard frontend files missing in %s: %s", STATIC_DIR, ", ".join(missing_files))

    app = dash.build_app()
    try:
        routes = sorted({
            f"{r.method} {r.resource.canonical}"
            for r in app.router.routes()
            if r.method not in ("HEAD", "*") and r.resource is not None
        })
        log.info("Dashboard routes registered (%s): %s", len(routes), "; ".join(routes))
    except Exception:
        log.debug("Could not list dashboard routes.", exc_info=True)
    log.info("Dashboard frontend folder: %s (files ok: %s)", STATIC_DIR, not missing_files)

    dash.session_cleanup_task = asyncio.create_task(
        dash._session_cache_cleanup(),
        name="dashboard_session_cache_cleanup"
    )

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except Exception:
        await runner.cleanup()
        raise

    log.info("Web server listening on 0.0.0.0:%s. Dashboard: /dashboard | Health: /health", port)
    return runner
