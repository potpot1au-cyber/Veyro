"""
Vexor Data Centre  (v2 - hardened)
=====================================

Uses a private Discord server as free, durable storage for the bot's SQLite
data (handy on hosts with an ephemeral disk, e.g. Render's free tier).

Layout inside the data centre server  (UNCHANGED from v1)
---------------------------------------------------------
◤ DATA CENTRE ◢
    #global-data            <- global snapshots + live status embed
🛰️ <Guild name>
    💾｜data-vault          <- gzip snapshots of that guild's rows
    📡｜overview            <- live status embed (edited in place)
    🗂️｜ledger              <- append-only log of syncs / restores

What's new in v2
----------------
* Consistent read-only snapshots + SQLite integrity check before every upload.
  A corrupt local database can never overwrite a good vault.
* Per-part SHA-256 checksums and upload size verification, with automatic
  retries. Failed uploads are cleaned up instead of leaving broken snapshots.
* Smarter retention: newest N snapshots PLUS one snapshot per day for the last
  7 days, so a bad sync can't erase your history within minutes.
* Self-heal on every startup: if a database file or table is missing/empty
  locally but exists in the vault, it is restored automatically (fill-only,
  never overwrites populated tables). Fixes e.g. a wiped quarantine database.
* Restore is hardened: validates the snapshot belongs to the right server,
  survives schema changes, and reports skipped rows instead of failing.
* Old v1 snapshots are still fully readable.
* Health tracking (Healthy / Degraded / Error) shown in the overview embeds.
* Everything is OWNER ONLY, including the new tools below.
* Overflow servers: once the active data centre server gets close to
  Discord's per-server channel cap, brand-new sections are created on the
  next registered server instead (managed from the Dashboard). A section
  that already exists somewhere is never moved.

Owner-only commands
-------------------
Setup (making a server the data centre) is done from the Vexor
Dashboard's owner-only Data Centre page, not a slash command.
/datacentre status      Health dashboard (databases, snapshots, next sync).
/datacentre sync        Force a sync right now.
/datacentre verify      Download the latest snapshots, check their checksums,
                        and compare them table-by-table with the live data.

Optional environment variables
------------------------------
DATA_CENTRE_GUILD_ID           Pin the data centre server explicitly.
DATA_CENTRE_INTERVAL_MINUTES   Sync interval (default 10).
DATA_CENTRE_KEEP               Newest snapshots kept per vault (default 5).
DATA_CENTRE_DAILY_DAYS         Extra one-per-day snapshots kept (default 7, 0=off).
DATA_CENTRE_EXCLUDE_TABLES     Comma-separated tables to skip (e.g. message_activity).
DATA_CENTRE_ALLOW_FOREIGN_OWNER=1   Allow a data centre server NOT owned by you.
DATA_CENTRE_CHANNEL_SAFETY_MARGIN   Channels to keep spare before a server counts as
                                "full" and overflow switches to the next one (default 20).
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import time
import zlib
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("Vexor.DataCentre")


def _env_int(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


# ============================================================
# CONSTANTS
# ============================================================

COLOR = discord.Color.from_rgb(88, 101, 242)
SUCCESS = discord.Color.green()
DANGER = discord.Color.red()
WARNING = discord.Color.orange()

GLOBAL_CATEGORY_NAME = "◤ DATA CENTRE ◢"
GLOBAL_CHANNEL_NAME = "global-data"
GUILD_CATEGORY_PREFIX = "🛰️ "

CHANNEL_NAMES = {
    "vault": "💾｜data-vault",
    "overview": "📡｜overview",
    "ledger": "🗂️｜ledger",
}

TOPIC_RE = re.compile(r"\[vexor-dc (?:(global)|guild=(\d+) role=(vault|overview|ledger))\]")

# Reads BOTH v1 (old) and v2 (new) snapshot headers.
HEADER_RE = re.compile(
    r"^SNAPSHOT v(?P<v>[12]) id=(?P<id>\w+) part=(?P<part>\d+)/(?P<total>\d+) "
    r"sha=(?P<sha>[0-9a-f]{64}) at=(?P<at>\d+)"
    r"(?: psha=(?P<psha>[0-9a-f]{64}))?"
    r"(?: rows=(?P<rows>\d+))?"
)
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

FOOTER = "Vexor Data Centre"          # keep identical: used to find status embeds
STATE_FILE_NAME = "data_centre_state.json"

INTERVAL_MINUTES = _env_int("DATA_CENTRE_INTERVAL_MINUTES", 10, 1)
KEEP_SNAPSHOTS = _env_int("DATA_CENTRE_KEEP", 5, 1)
DAILY_KEEP_DAYS = _env_int("DATA_CENTRE_DAILY_DAYS", 7, 0)
EXCLUDED_TABLES = {"sqlite_sequence"} | {
    t.strip() for t in os.getenv("DATA_CENTRE_EXCLUDE_TABLES", "").split(",") if t.strip()
}

MAX_PART_BYTES = 8 * 1024 * 1024       # stay safely under Discord upload limits
UPLOAD_RETRIES = 3
IN_FLIGHT_GRACE = 30 * 60              # never delete incomplete groups newer than this

# Multiple data centre servers: once the active one is close to Discord's
# per-guild channel cap, brand-new sections start going to the next
# registered server instead. A server that ALREADY holds a section for a
# tracked guild is never touched - this only decides where a NEW section
# (one that doesn't exist anywhere yet) gets created.
DISCORD_CHANNEL_HARD_CAP = 500          # Discord's actual per-guild channel/category cap
SECTION_CHANNEL_COST = 4                # 1 category + vault/overview/ledger channels
CENTRE_CHANNEL_SAFETY_MARGIN = _env_int("DATA_CENTRE_CHANNEL_SAFETY_MARGIN", 20, 0)

OWNER_DENIED = "⛔ Access Denied. Only the Vexor bot owner can use this command."

HEALTH = {
    "starting": ("⚪", "Starting"),
    "waiting": ("⚪", "Waiting for setup"),
    "ok": ("🟢", "Healthy"),
    "degraded": ("🟡", "Degraded"),
    "error": ("🔴", "Error"),
}


class SourceIntegrityError(RuntimeError):
    """A local SQLite file failed its integrity check."""


class UploadVerifyError(RuntimeError):
    """Discord stored a different number of bytes than we sent."""


# ============================================================
# LOCAL STORAGE HELPERS (blocking; run via asyncio.to_thread)
# ============================================================

def db_sources() -> dict[str, Path]:
    """Every SQLite file the bot uses. Add new files here if you add more."""
    return {
        "bot_data": Path(os.getenv("BOT_DB_PATH", "bot_data.sqlite3")),
        "quarantine": Path(__file__).resolve().parent.parent / "vexor_quarantine.db",
        # Dashboard-only Honeypot + Quarantine & Appeals (dashboard/security_dashboard.py).
        # Without this entry it isn't backed up or self-healed, so every
        # restart/redeploy on Render's ephemeral disk wipes its config,
        # active quarantines and appeal history back to empty.
        "security_dashboard": Path(__file__).resolve().parent.parent / "vexor_security_dashboard.db",
    }


def state_path() -> Path:
    # Lives next to the main DB so both disappear together on a fresh disk.
    return Path(os.getenv("BOT_DB_PATH", "bot_data.sqlite3")).resolve().parent / STATE_FILE_NAME


def load_state() -> dict:
    try:
        with open(state_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _json_default(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"__b64__": base64.b64encode(bytes(value)).decode("ascii")}
    return str(value)


def _json_hook(obj):
    if len(obj) == 1 and "__b64__" in obj:
        return base64.b64decode(obj["__b64__"])
    return obj


def canonical_bytes(payload: dict) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_json_default,
    ).encode("utf-8")


def open_readonly(path: Path) -> sqlite3.Connection:
    """Read-only connection: the data centre can never modify live data while reading."""
    con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=20)
    con.isolation_level = None
    con.execute("PRAGMA busy_timeout=20000")
    return con


def quick_check(con: sqlite3.Connection) -> str | None:
    """Returns None when healthy, otherwise a short description of the problem."""
    rows = [r[0] for r in con.execute("PRAGMA quick_check")]
    return None if rows == ["ok"] else (rows[0] if rows else "unknown problem")


def collect_sources() -> tuple[dict[int, dict], dict]:
    """
    Read every source DB inside one consistent read transaction per file and
    split rows into per-guild and global payloads.

    Raises SourceIntegrityError if any database is corrupt, so a damaged
    local file can never be uploaded over a good vault.
    """
    guild_data: dict[int, dict] = defaultdict(lambda: {"databases": {}})
    global_data: dict = {"databases": {}, "files": {}}

    for db_name, path in db_sources().items():
        if not path.exists():
            continue

        try:
            con = open_readonly(path)
        except sqlite3.OperationalError:
            raise
        except sqlite3.DatabaseError as exc:
            raise SourceIntegrityError(f"{db_name}: {exc}") from exc

        try:
            problem = quick_check(con)

            if problem:
                raise SourceIntegrityError(f"{db_name}: {problem}")

            con.execute("BEGIN")

            tables = con.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()

            for table, schema in tables:
                if table in EXCLUDED_TABLES or not IDENT_RE.match(table):
                    continue

                columns = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
                rows = con.execute(f'SELECT * FROM "{table}"').fetchall()

                if not rows:
                    continue

                if "guild_id" in columns:
                    index = columns.index("guild_id")
                    buckets: dict[int, list] = defaultdict(list)

                    for row in rows:
                        try:
                            buckets[int(row[index])].append(list(row))
                        except (TypeError, ValueError):
                            continue

                    for gid, bucket in buckets.items():
                        bucket.sort(key=lambda r: json.dumps(r, default=str))
                        guild_data[gid]["databases"].setdefault(db_name, {})[table] = {
                            "schema": schema,
                            "columns": columns,
                            "rows": bucket,
                        }
                else:
                    ordered = sorted(
                        (list(r) for r in rows),
                        key=lambda r: json.dumps(r, default=str),
                    )
                    global_data["databases"].setdefault(db_name, {})[table] = {
                        "schema": schema,
                        "columns": columns,
                        "rows": ordered,
                    }

            con.execute("COMMIT")

        except sqlite3.OperationalError:
            raise          # locked / busy: transient, retry next cycle

        except sqlite3.DatabaseError as exc:
            raise SourceIntegrityError(f"{db_name}: {exc}") from exc

        finally:
            con.close()

    prefixes = Path("prefixes.json")

    if prefixes.exists():
        try:
            global_data["files"]["prefixes.json"] = prefixes.read_text(encoding="utf-8")
        except OSError:
            pass

    return dict(guild_data), global_data


def local_db_report() -> dict[str, dict]:
    """Quick health facts about every source database (for /datacentre status)."""
    report: dict[str, dict] = {}

    for name, path in db_sources().items():
        if not path.exists():
            report[name] = {"exists": False}
            continue

        entry: dict = {"exists": True, "size": path.stat().st_size}

        try:
            con = open_readonly(path)

            try:
                entry["problem"] = quick_check(con)
                entry["tables"] = con.execute(
                    "SELECT COUNT(*) FROM sqlite_master "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchone()[0]
            finally:
                con.close()

        except sqlite3.Error as exc:
            entry["problem"] = str(exc)[:120]

        report[name] = entry

    return report


def prepare_blob(payload: dict) -> tuple[str, bytes]:
    raw = canonical_bytes(payload)
    return hashlib.sha256(raw).hexdigest(), gzip.compress(raw, compresslevel=6)


def payload_stats(payload: dict) -> tuple[int, dict[str, int]]:
    tables: dict[str, int] = {}

    for db_tables in payload.get("databases", {}).values():
        for table, info in db_tables.items():
            tables[table] = tables.get(table, 0) + len(info["rows"])

    return sum(tables.values()), tables


def table_fingerprints(payload: dict) -> dict[str, tuple[int, str]]:
    """(row count, sha256) for every table, used to compare snapshot vs live data."""
    result: dict[str, tuple[int, str]] = {}

    for db_name, tables in payload.get("databases", {}).items():
        for table, info in tables.items():
            raw = json.dumps(
                info["rows"],
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                default=_json_default,
            ).encode("utf-8")
            result[f"{db_name}.{table}"] = (len(info["rows"]), hashlib.sha256(raw).hexdigest())

    return result


def validate_payload(payload, guild_id: int | None) -> None:
    """Refuse snapshots that are malformed or belong to a different server."""
    if not isinstance(payload, dict) or not isinstance(payload.get("databases"), dict):
        raise ValueError("snapshot is malformed")

    if guild_id is not None:
        found = payload.get("guild_id")

        if found is not None and int(found) != int(guild_id):
            raise ValueError(f"snapshot belongs to server {found}, expected {guild_id}")


def apply_payload(payload: dict, guild_id: int | None, mode: str = "replace") -> dict:
    """
    Write a snapshot back into the local databases.

    mode="replace"  Snapshot wins: this scope's rows are replaced (fresh disk restore).
    mode="fill"     Self-heal: only tables that are EMPTY locally are filled; populated
                    tables are never touched.

    Each table is restored inside a savepoint. If a bulk insert fails (for
    example after a schema change) it falls back to row-by-row and counts the
    rows it had to skip instead of aborting the whole restore.
    """
    sources = db_sources()
    result = {"restored": 0, "skipped": 0, "tables": []}

    for db_name, tables in payload.get("databases", {}).items():
        path = sources.get(db_name)

        if path is None:
            logger.warning("Snapshot references unknown database %r; skipped.", db_name)
            continue

        path.parent.mkdir(parents=True, exist_ok=True)

        con = sqlite3.connect(path, timeout=30)
        con.isolation_level = None

        try:
            con.execute("BEGIN IMMEDIATE")

            for table, info in tables.items():
                if not IDENT_RE.match(table):
                    continue

                exists = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()

                if not exists:
                    schema = info.get("schema") or ""

                    if (
                        schema.upper().startswith("CREATE TABLE")
                        and ";" not in schema
                    ):
                        con.execute(schema)
                    else:
                        continue

                local_cols = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
                usable = [
                    c for c in info["columns"]
                    if c in local_cols and IDENT_RE.match(c)
                ]

                if not usable:
                    continue

                positions = [info["columns"].index(c) for c in usable]
                scoped = guild_id is not None and "guild_id" in local_cols

                if mode == "fill":
                    if scoped:
                        existing = con.execute(
                            f'SELECT COUNT(*) FROM "{table}" WHERE guild_id=?', (guild_id,)
                        ).fetchone()[0]
                    else:
                        existing = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]

                    if existing:
                        continue

                column_sql = ", ".join(f'"{c}"' for c in usable)
                marks = ", ".join("?" for _ in usable)
                sql = f'INSERT OR REPLACE INTO "{table}" ({column_sql}) VALUES ({marks})'
                data = [[row[p] for p in positions] for row in info["rows"]]

                def purge():
                    if mode != "replace":
                        return
                    if scoped:
                        con.execute(f'DELETE FROM "{table}" WHERE guild_id=?', (guild_id,))
                    elif guild_id is None:
                        con.execute(f'DELETE FROM "{table}"')

                con.execute("SAVEPOINT tbl")

                try:
                    purge()
                    con.executemany(sql, data)
                    result["restored"] += len(data)

                except sqlite3.Error:
                    con.execute("ROLLBACK TO tbl")
                    purge()

                    for values in data:
                        try:
                            con.execute(sql, values)
                            result["restored"] += 1
                        except sqlite3.Error:
                            result["skipped"] += 1

                finally:
                    con.execute("RELEASE tbl")

                result["tables"].append(f"{db_name}.{table}")

            con.execute("COMMIT")

        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

        finally:
            con.close()

    if guild_id is None:
        for name, text in payload.get("files", {}).items():
            if name == "prefixes.json" and not Path(name).exists():
                Path(name).write_text(text, encoding="utf-8")

    return result


# ============================================================
# SNAPSHOT GROUP HELPERS (pure functions)
# ============================================================

def is_complete(group: dict) -> bool:
    return all(i in group["parts"] for i in range(1, group["total"] + 1))


def plan_retention(groups: dict, order: list[str], now: float,
                   keep: int = KEEP_SNAPSHOTS, daily_days: int = DAILY_KEEP_DAYS):
    """
    Decide which snapshots survive pruning.

    Keeps: the newest `keep` COMPLETE snapshots, the newest complete one no matter
    what, one snapshot per UTC day for `daily_days` days, and any incomplete
    group younger than 30 minutes (it may still be uploading).
    Returns (keep_ids, delete_ids).
    """
    complete_order = [sid for sid in order if is_complete(groups[sid])]
    keep_ids = set(complete_order[:keep])

    if complete_order:
        keep_ids.add(complete_order[0])

    if daily_days > 0:
        cutoff = now - daily_days * 86400
        seen_days: set[int] = set()

        for sid in complete_order:
            group = groups[sid]

            if group["at"] < cutoff:
                continue

            day = group["at"] // 86400

            if day in seen_days:
                continue

            seen_days.add(day)
            keep_ids.add(sid)

    for sid in order:
        if not is_complete(groups[sid]) and now - groups[sid]["at"] < IN_FLIGHT_GRACE:
            keep_ids.add(sid)

    return keep_ids, [sid for sid in order if sid not in keep_ids]


def fmt_ts(timestamp: float, style: str = "R") -> str:
    return discord.utils.format_dt(datetime.fromtimestamp(timestamp, tz=timezone.utc), style)


# ============================================================
# SECTION MODEL
# ============================================================

class Section:
    """The three channels that belong to one guild inside the data centre."""

    def __init__(self):
        self.vault: discord.TextChannel | None = None
        self.overview: discord.TextChannel | None = None
        self.ledger: discord.TextChannel | None = None

    @property
    def complete(self) -> bool:
        return bool(self.vault and self.overview and self.ledger)


def embed(title, description=None, color=COLOR):
    e = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=datetime.now(timezone.utc),
    )
    e.set_footer(text=FOOTER)
    return e


# ============================================================
# OWNER-ONLY GUARD
# ============================================================

async def require_owner(interaction: discord.Interaction) -> bool:
    """Every data centre command calls this FIRST. Non-owners get nothing."""
    if await interaction.client.is_owner(interaction.user):
        return True

    logger.warning(
        "Blocked non-owner %s (%s) from a data centre command.",
        interaction.user, interaction.user.id,
    )

    try:
        if interaction.response.is_done():
            await interaction.followup.send(OWNER_DENIED, ephemeral=True)
        else:
            await interaction.response.send_message(OWNER_DENIED, ephemeral=True)
    except discord.HTTPException:
        pass

    return False


# ============================================================
# COG
# ============================================================

class DataCentre(commands.Cog):

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        self.task: asyncio.Task | None = None

        self.state = load_state()
        self.centre_id: int | None = None
        self.sections: dict[int, Section] = {}
        self.global_channel: discord.TextChannel | None = None

        self.hashes: dict[str, str] = {}
        self.info: dict[str, dict] = {}

        self.healed = False
        self.overviews_refreshed = False
        self.last_ledger_error: dict[int, str] = {}
        self.health: dict = {
            "status": "starting",
            "detail": "",
            "last_cycle_at": None,
            "last_ok_at": None,
            "duration": None,
            "next_at": None,
        }

    # --------------------------------------------------------
    # LIFECYCLE
    # --------------------------------------------------------

    async def cog_load(self):
        self.task = asyncio.create_task(self._run(), name="data_centre_loop")

    async def cog_unload(self):
        if self.task:
            self.task.cancel()

        # Best-effort final sync so a clean shutdown loses nothing.
        if self.centre_id and self.state.get("initialised") and not self.lock.locked():
            try:
                await asyncio.wait_for(self.sync_all(), timeout=25)
            except Exception:
                logger.exception("Final data centre sync failed.")

    def set_health(self, status: str, detail: str = ""):
        self.health["status"] = status
        self.health["detail"] = detail

    async def _run(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(3)  # let every cog finish creating its tables

        while not self.bot.is_closed():
            started = time.time()
            previous_status = self.health["status"]

            try:
                async with self.lock:
                    centre = await self.resolve_centre()

                    if centre is None:
                        self.set_health(
                            "waiting",
                            "No data centre server yet. Set one up from the Dashboard.",
                        )
                    else:
                        await self.cycle(centre)

            except asyncio.CancelledError:
                raise

            except Exception as exc:
                logger.exception("Data centre cycle failed.")
                self.set_health("error", str(exc)[:300])

            now = time.time()
            self.health["last_cycle_at"] = now
            self.health["duration"] = now - started
            self.health["next_at"] = now + INTERVAL_MINUTES * 60

            if self.health["status"] != previous_status:
                try:
                    await self.update_global_overview()
                except Exception:
                    logger.exception("Could not refresh the global overview.")

            await asyncio.sleep(INTERVAL_MINUTES * 60)

    async def cycle(self, centre: discord.Guild):
        """One full pass: setup/restore (first run) -> self-heal -> sync."""
        if not self.state.get("initialised"):
            report = await self.bootstrap(centre)
            self.healed = True
            result = report["sync"]

        else:
            self.centre_id = centre.id

            if not self.sections and self.global_channel is None:
                self.rescan_all_centres()

            if not self.healed:
                await self.heal()
                self.healed = True

            result = await self.sync_all(locked=True)

        self.record_result(result)

        if not self.overviews_refreshed and not result.get("blocked"):
            self.overviews_refreshed = True

            for guild in self.bot.guilds:
                await self.update_overview(guild)

            await self.update_global_overview()

    def record_result(self, result: dict):
        if result.get("blocked"):
            self.set_health("error", result["errors"][0][:300])
        elif result["errors"]:
            self.set_health("degraded", result["errors"][0][:300])
        else:
            self.set_health("ok", "")
            self.health["last_ok_at"] = time.time()

    # --------------------------------------------------------
    # CENTRE DISCOVERY
    # --------------------------------------------------------

    async def resolve_centre(self) -> discord.Guild | None:
        """Env var > saved state > owner-owned guild containing marker channels."""
        env = os.getenv("DATA_CENTRE_GUILD_ID", "").strip()

        if env.isdigit():
            guild = self.bot.get_guild(int(env))

            if guild:
                return guild

        saved = self.state.get("centre_guild_id")

        if saved:
            guild = self.bot.get_guild(int(saved))

            if guild:
                return guild

        # Fresh disk: look for an owner-owned guild that already holds a data centre.
        for guild in self.bot.guilds:
            if not any(
                (m := TOPIC_RE.search(ch.topic or "")) and m.group(1)
                for ch in guild.text_channels
            ):
                continue

            if await self.bot.is_owner(discord.Object(id=guild.owner_id)):
                return guild

        return None

    @property
    def centre(self) -> discord.Guild | None:
        return self.bot.get_guild(self.centre_id) if self.centre_id else None

    # ---- Overflow servers (server 2, server 3, ...) ----
    # The primary ("the" data centre, state["centre_guild_id"]) behaves
    # exactly as before. Overflow servers are purely additive: a brand-new
    # list in state, defaulting to [] when absent, so existing installs and
    # their state file need no migration.

    def overflow_centre_ids(self) -> list[int]:
        ids = self.state.get("overflow_centre_guild_ids") or []
        return [int(i) for i in ids if str(i).isdigit()]

    def set_overflow_centre_ids(self, ids: list[int]) -> None:
        self.state["overflow_centre_guild_ids"] = [int(i) for i in ids]

    def all_centres(self) -> list[discord.Guild]:
        """Every registered data centre server the bot can currently see,
        primary first, in the order overflow was added. A server that is
        registered but the bot has left simply drops out of this list -
        its already-created sections are untouched either way."""
        guilds: list[discord.Guild] = []
        seen: set[int] = set()

        primary = self.centre

        if primary is not None:
            guilds.append(primary)
            seen.add(primary.id)

        for gid in self.overflow_centre_ids():
            if gid in seen:
                continue

            guild = self.bot.get_guild(gid)

            if guild is not None:
                guilds.append(guild)
                seen.add(gid)

        return guilds

    @staticmethod
    def centre_has_room(guild: discord.Guild) -> bool:
        """Room for at least one more Section (1 category + 3 channels)
        before the server is considered "full" and overflow should switch
        to the next registered server."""
        return (
            len(guild.channels) + SECTION_CHANNEL_COST
            <= DISCORD_CHANNEL_HARD_CAP - CENTRE_CHANNEL_SAFETY_MARGIN
        )

    def pick_target_centre(self) -> discord.Guild | None:
        """Where a BRAND NEW section should be created: the first
        registered server (in priority order) that still has room, or the
        last registered server if every one of them is full (best effort -
        still tries, rather than refusing outright). Never used for a
        guild that already has a section somewhere; see ensure_section()."""
        centres = self.all_centres()

        if not centres:
            return None

        for guild in centres:
            if self.centre_has_room(guild):
                return guild

        return centres[-1]

    def _scan_one(self, centre: discord.Guild) -> None:
        """Merge one server's sections/global channel into self.sections,
        WITHOUT resetting what's already been found in other servers."""
        for channel in centre.text_channels:
            match = TOPIC_RE.search(channel.topic or "")

            if not match:
                continue

            if match.group(1):
                self.global_channel = channel
                continue

            section = self.sections.setdefault(int(match.group(2)), Section())
            setattr(section, match.group(3), channel)

    def scan_centre(self, centre: discord.Guild) -> None:
        """Rebuild section map from one server's channel topics
        (rename-safe, survives restarts). Kept for callers that only ever
        dealt with a single centre server."""
        self.sections = {}
        self.global_channel = None
        self._scan_one(centre)

    def rescan_all_centres(self) -> None:
        """Same as scan_centre(), but across every registered data centre
        server (primary + overflow), so a section already created on
        server 2/3 is still found after a restart."""
        self.sections = {}
        self.global_channel = None

        for guild in self.all_centres():
            self._scan_one(guild)

    @staticmethod
    def overwrites(centre: discord.Guild):
        return {
            centre.default_role: discord.PermissionOverwrite(view_channel=False),
            centre.me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                embed_links=True,
                attach_files=True,
            ),
        }

    # --------------------------------------------------------
    # STRUCTURE BUILDING  (same layout as v1)
    # --------------------------------------------------------

    async def ensure_global(self, centre: discord.Guild) -> list[str]:
        created = []

        if self.global_channel is not None:
            return created

        category = discord.utils.get(centre.categories, name=GLOBAL_CATEGORY_NAME)

        if category is None:
            category = await centre.create_category(
                GLOBAL_CATEGORY_NAME,
                overwrites=self.overwrites(centre),
                reason="Vexor data centre setup",
            )

        self.global_channel = await centre.create_text_channel(
            GLOBAL_CHANNEL_NAME,
            category=category,
            topic="[vexor-dc global] Global (non-server) data. Managed by Vexor - do not edit.",
            overwrites=self.overwrites(centre),
            reason="Vexor data centre setup",
        )

        created.append(GLOBAL_CHANNEL_NAME)
        return created

    async def ensure_section(self, guild: discord.Guild) -> list[str]:
        section = self.sections.setdefault(guild.id, Section())
        created = []

        category = next(
            (
                ch.category
                for ch in (section.vault, section.overview, section.ledger)
                if ch is not None and ch.category is not None
            ),
            None,
        )

        # A section that already exists (even partially) NEVER moves - fill
        # any missing channel in the same server/category it already has.
        # Only a brand-new section (no channels anywhere yet) picks a
        # target server, using the first registered one with room.
        centre = category.guild if category is not None else self.pick_target_centre()

        if centre is None:
            return []

        wanted_name = f"{GUILD_CATEGORY_PREFIX}{guild.name}"[:100]

        if category is None:
            category = await centre.create_category(
                wanted_name,
                overwrites=self.overwrites(centre),
                reason=f"Vexor data centre: {guild.name}",
            )

            created.append(wanted_name)

        elif category.name != wanted_name:
            try:
                await category.edit(name=wanted_name, reason="Server renamed")
            except discord.HTTPException:
                logger.warning("Could not rename category for %s.", guild.id)

        for role, channel_name in CHANNEL_NAMES.items():
            if getattr(section, role) is not None:
                continue

            channel = await centre.create_text_channel(
                channel_name,
                category=category,
                topic=(
                    f"[vexor-dc guild={guild.id} role={role}] "
                    f"{guild.name} - managed by Vexor, do not edit."
                )[:1000],
                overwrites=self.overwrites(centre),
                reason=f"Vexor data centre: {guild.name}",
            )

            setattr(section, role, channel)
            created.append(channel_name)

        if created:
            await self.ledger(guild.id, f"🆕 Section created ({len(created)} items).")

        return created

    async def build_all(self, centre: discord.Guild, progress=None) -> dict:
        self.centre_id = centre.id
        self.rescan_all_centres()

        summary = {"created": 0, "existing": 0, "errors": []}

        try:
            made = await self.ensure_global(centre)
            summary["created"] += len(made)
        except discord.HTTPException as exc:
            summary["errors"].append(f"global: {exc}")

        guilds = list(self.bot.guilds)

        for index, guild in enumerate(guilds, start=1):
            try:
                made = await self.ensure_section(guild)

                if made:
                    summary["created"] += 1
                else:
                    summary["existing"] += 1

            except discord.HTTPException as exc:
                summary["errors"].append(f"{guild.name}: {exc}")

            if progress:
                await progress(index, len(guilds), guild.name)

        return summary

    # --------------------------------------------------------
    # LEDGER + OVERVIEW
    # --------------------------------------------------------

    async def ledger(self, guild_id: int, text: str):
        section = self.sections.get(guild_id)

        if not section or not section.ledger:
            return

        try:
            await section.ledger.send(
                f"{discord.utils.format_dt(datetime.now(timezone.utc), 'T')} {text}",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            logger.warning("Ledger write failed for %s.", guild_id)

    async def ledger_error(self, guild_id: int, text: str):
        """Log a problem once; repeats of the same problem don't spam the ledger."""
        if self.last_ledger_error.get(guild_id) == text:
            return

        self.last_ledger_error[guild_id] = text
        await self.ledger(guild_id, text)

    async def _upsert_status(self, channel: discord.TextChannel, new_embed: discord.Embed):
        try:
            async for message in channel.history(limit=60):
                if (
                    message.author.id == self.bot.user.id
                    and message.embeds
                    and message.embeds[0].footer.text == FOOTER
                ):
                    await message.edit(embed=new_embed)
                    return

            await channel.send(embed=new_embed)

        except discord.HTTPException:
            logger.warning("Status update failed in #%s.", channel.name)

    @staticmethod
    def retention_text() -> str:
        if DAILY_KEEP_DAYS:
            return f"{KEEP_SNAPSHOTS} latest + {DAILY_KEEP_DAYS} daily"
        return f"{KEEP_SNAPSHOTS} snapshots"

    def health_field(self) -> tuple[str, str]:
        emoji, label = HEALTH.get(self.health["status"], HEALTH["starting"])
        text = f"{emoji} **{label}**"

        if self.health["detail"]:
            text += f"\n{self.health['detail'][:300]}"

        return "Health", text

    async def update_overview(self, guild: discord.Guild):
        section = self.sections.get(guild.id)

        if not section or not section.overview:
            return

        info = self.info.get(str(guild.id))

        e = embed(f"📡 {guild.name}", f"Server ID: `{guild.id}`")

        if guild.icon:
            e.set_thumbnail(url=guild.icon.url)

        name, value = self.health_field()
        e.add_field(name=name, value=value, inline=False)
        e.add_field(name="Members", value=str(guild.member_count or "?"), inline=True)

        if info:
            e.add_field(name="Last sync", value=fmt_ts(info["at"]), inline=True)
            e.add_field(name="Snapshot", value=f"`{info['id']}`", inline=True)

            rows = info.get("rows")
            prev = info.get("prev_rows")
            rows_text = "—" if rows is None else f"{rows:,}"

            if rows is not None and isinstance(prev, int) and rows != prev:
                rows_text += f" ({rows - prev:+,})"

            e.add_field(name="Rows", value=rows_text, inline=True)
            e.add_field(name="Size", value=f"{info['size'] / 1024:.1f} KB", inline=True)
            e.add_field(name="Retention", value=self.retention_text(), inline=True)

            if info.get("tables"):
                listing = "\n".join(
                    f"`{t}` - {n}" for t, n in sorted(info["tables"].items())
                )
                e.add_field(name="Tables", value=listing[:1000] or "None", inline=False)
        else:
            e.add_field(
                name="Status",
                value="Waiting for the first snapshot (no stored data for this server yet).",
                inline=False,
            )

        if self.health["next_at"]:
            e.add_field(name="Next check", value=fmt_ts(self.health["next_at"]), inline=True)

        await self._upsert_status(section.overview, e)

    async def update_global_overview(self):
        if not self.global_channel:
            return

        info = self.info.get("global")

        e = embed("◤ Global Data ◢", "Data that is not tied to a single server.")

        name, value = self.health_field()
        e.add_field(name=name, value=value, inline=False)

        if info:
            e.add_field(name="Last sync", value=fmt_ts(info["at"]), inline=True)
            e.add_field(name="Snapshot", value=f"`{info['id']}`", inline=True)
            e.add_field(name="Size", value=f"{info['size'] / 1024:.1f} KB", inline=True)
        else:
            e.add_field(name="Status", value="No global data stored yet.", inline=False)

        e.add_field(name="Tracked servers", value=str(len(self.sections)), inline=True)
        e.add_field(name="Retention", value=self.retention_text(), inline=True)

        if self.health["last_ok_at"]:
            e.add_field(name="Last healthy cycle", value=fmt_ts(self.health["last_ok_at"]), inline=True)

        await self._upsert_status(self.global_channel, e)

    # --------------------------------------------------------
    # SNAPSHOT STORAGE
    # --------------------------------------------------------

    async def _scan_vault(self, vault: discord.TextChannel, limit=400):
        """Group snapshot messages by snapshot id, newest first (reads v1 + v2)."""
        groups: dict[str, dict] = {}
        order: list[str] = []

        async for message in vault.history(limit=limit):
            if message.author.id != self.bot.user.id or not message.attachments:
                continue

            match = HEADER_RE.match(message.content or "")

            if not match:
                continue

            sid = match["id"]
            group = groups.get(sid)

            if group is None:
                group = groups[sid] = {
                    "total": int(match["total"]),
                    "sha": match["sha"],
                    "at": int(match["at"]),
                    "rows": int(match["rows"]) if match["rows"] else None,
                    "parts": {},
                    "psha": {},
                }
                order.append(sid)

            part = int(match["part"])
            group["parts"].setdefault(part, message)
            group["psha"].setdefault(part, match["psha"])

        return groups, order

    async def known_hash(self, key: str, vault: discord.TextChannel) -> str | None:
        if key in self.hashes:
            return self.hashes[key]

        try:
            groups, order = await self._scan_vault(vault, limit=60)
        except discord.HTTPException:
            return None

        for sid in order:
            group = groups[sid]

            if is_complete(group):
                self.hashes[key] = group["sha"]

                # Hydrate the overview after a restart so it never says "waiting".
                self.info.setdefault(key, {
                    "id": sid,
                    "at": group["at"],
                    "size": sum(m.attachments[0].size for m in group["parts"].values()),
                    "rows": group["rows"],
                    "tables": {},
                })
                return group["sha"]

        return None

    async def load_latest(self, vault: discord.TextChannel,
                          expect_gid: int | None = None) -> tuple[dict, str, dict] | None:
        """
        Newest snapshot that passes EVERY check (complete, per-part checksum,
        gzip, whole-payload checksum, structure, owner server). Older ones are
        only used if a newer one is provably corrupt, never because of a
        network hiccup (those errors propagate).
        """
        groups, order = await self._scan_vault(vault)

        for sid in order:
            group = groups[sid]

            if not is_complete(group):
                continue

            try:
                blob = b""

                for index in range(1, group["total"] + 1):
                    part = await group["parts"][index].attachments[0].read()
                    expected = group["psha"].get(index)

                    if expected and hashlib.sha256(part).hexdigest() != expected:
                        raise ValueError(f"part {index} failed its checksum")

                    blob += part

                raw = gzip.decompress(blob)

                if hashlib.sha256(raw).hexdigest() != group["sha"]:
                    raise ValueError("whole-snapshot checksum mismatch")

                payload = json.loads(raw.decode("utf-8"), object_hook=_json_hook)
                validate_payload(payload, expect_gid)

            except (OSError, EOFError, zlib.error, ValueError) as exc:
                logger.warning("Snapshot %s rejected (%s). Trying an older one.", sid, exc)
                continue

            return payload, sid, {"at": group["at"], "rows": group["rows"]}

        return None

    async def _send_part(self, vault, header: str, data: bytes, filename: str) -> discord.Message:
        """Upload one part with retries, then verify Discord stored every byte.

        A 429 is not an ordinary transient failure: retrying it on the same
        short, fixed backoff as everything else just adds more requests
        inside Discord's own rate-limit window, which can prolong or worsen
        a GLOBAL rate limit that then affects every other feature of the
        bot. When the response carries a Retry-After, that exact delay (plus
        a small margin) is honored instead - and a global 429 aborts this
        part's retries immediately rather than burning through all 3
        attempts back-to-back, so one upload can't keep adding fuel to an
        outage every sync cycle."""
        last: Exception | None = None

        for attempt in range(UPLOAD_RETRIES):
            try:
                message = await vault.send(
                    header,
                    file=discord.File(io.BytesIO(data), filename=filename),
                    allowed_mentions=discord.AllowedMentions.none(),
                )

                if not message.attachments or message.attachments[0].size != len(data):
                    try:
                        await message.delete()
                    except discord.HTTPException:
                        pass

                    raise UploadVerifyError(f"{filename}: stored size did not match")

                return message

            except discord.Forbidden:
                raise

            except (discord.HTTPException, UploadVerifyError) as exc:
                last = exc

                retry_after = None
                is_global = False
                if isinstance(exc, discord.HTTPException) and getattr(exc, "status", None) == 429:
                    response = getattr(exc, "response", None)
                    headers = getattr(response, "headers", None) or {}
                    try:
                        retry_after = float(headers.get("Retry-After"))
                    except (TypeError, ValueError):
                        retry_after = None
                    is_global = str(headers.get("X-RateLimit-Global", "")).lower() == "true"

                logger.warning(
                    "Upload attempt %s/%s failed: %s%s",
                    attempt + 1, UPLOAD_RETRIES, exc,
                    f" (retry_after={retry_after}, global={is_global})" if retry_after is not None else "",
                )

                if is_global:
                    # A global rate limit means EVERY feature of the bot is
                    # currently blocked, not just this upload - burning the
                    # remaining attempts here would only add to that same
                    # limit. Wait it out once, then stop; the next scheduled
                    # sync cycle will pick this guild back up.
                    await asyncio.sleep((retry_after or 5) + 1)
                    break

                delay = (retry_after + 0.5) if retry_after is not None else 2 * (attempt + 1)
                await asyncio.sleep(delay)

        raise last if last else RuntimeError("upload failed")

    async def push_snapshot(self, key: str, vault, payload: dict, label: str) -> dict:
        # The vault's OWN guild, not always the primary centre - a section
        # (and therefore its upload size limit) can live on an overflow
        # server with a different boost level.
        centre = vault.guild
        sha, blob = await asyncio.to_thread(prepare_blob, payload)

        guild_limit = int((centre.filesize_limit if centre else MAX_PART_BYTES) * 0.9)
        limit = max(1024, min(guild_limit, MAX_PART_BYTES))
        chunks = [blob[i:i + limit] for i in range(0, len(blob), limit)] or [b""]

        rows, tables = payload_stats(payload)
        at = int(time.time())
        sid = f"{at:x}{sha[:6]}"
        sent: list[discord.Message] = []

        try:
            for index, chunk in enumerate(chunks, start=1):
                header = (
                    f"SNAPSHOT v2 id={sid} part={index}/{len(chunks)} sha={sha} at={at} "
                    f"psha={hashlib.sha256(chunk).hexdigest()} rows={rows}\n"
                    f"{label[:100]}"
                )
                sent.append(await self._send_part(
                    vault, header, chunk, f"{key}-{sid}-p{index}of{len(chunks)}.json.gz"
                ))

        except Exception:
            # Never leave a half-uploaded snapshot behind.
            for message in sent:
                try:
                    await message.delete()
                except discord.HTTPException:
                    pass
            raise

        previous = self.info.get(key)

        self.hashes[key] = sha
        self.info[key] = {
            "id": sid,
            "at": at,
            "size": len(blob),
            "rows": rows,
            "prev_rows": previous.get("rows") if previous else None,
            "tables": tables,
        }

        # Only prune AFTER the new snapshot is fully uploaded and verified.
        await self.prune(vault)
        return self.info[key]

    async def prune(self, vault: discord.TextChannel):
        try:
            groups, order = await self._scan_vault(vault, limit=600)
            _, delete_ids = plan_retention(groups, order, time.time())

            for sid in delete_ids:
                for message in groups[sid]["parts"].values():
                    try:
                        await message.delete()
                    except discord.HTTPException:
                        pass

        except discord.HTTPException:
            logger.warning("Snapshot pruning failed.")

    # --------------------------------------------------------
    # SYNC (SQLite -> Discord)
    # --------------------------------------------------------

    @staticmethod
    def guild_payload(guild: discord.Guild, data: dict) -> dict:
        return {
            "version": 1,
            "scope": "guild",
            "guild_id": guild.id,
            "guild_name": guild.name,
            **data,
        }

    async def sync_all(self, force: bool = False, locked: bool = False) -> dict:
        if not locked:
            async with self.lock:
                return await self.sync_all(force=force, locked=True)

        centre = self.centre

        result = {"uploaded": 0, "unchanged": 0, "errors": [], "blocked": False}

        if centre is None:
            return result

        if not self.sections and self.global_channel is None:
            self.rescan_all_centres()

        try:
            guild_data, global_data = await asyncio.to_thread(collect_sources)

        except SourceIntegrityError as exc:
            logger.error("Local database failed its integrity check: %s", exc)
            result["blocked"] = True
            result["errors"].append(
                f"Local database failed its integrity check, uploads paused "
                f"(your vault was not touched): {str(exc)[:200]}"
            )
            return result

        # Global scope.
        if self.global_channel is None:
            try:
                await self.ensure_global(centre)
            except discord.HTTPException as exc:
                result["errors"].append(f"global: {exc}")

        if self.global_channel is not None and (
            global_data["databases"] or global_data["files"]
        ):
            try:
                await self._sync_scope(
                    "global", self.global_channel, global_data, "Global data", force, result
                )
                await self.update_global_overview()
            except discord.HTTPException as exc:
                result["errors"].append(f"global: {exc}")
            except UploadVerifyError as exc:
                result["errors"].append(f"global: {exc}")

        # Guild scopes.
        for guild in list(self.bot.guilds):
            if guild.id not in self.sections or not self.sections[guild.id].complete:
                try:
                    await self.ensure_section(guild)
                except discord.HTTPException as exc:
                    result["errors"].append(f"{guild.name}: {exc}")
                    continue

            section = self.sections[guild.id]
            data = guild_data.get(guild.id)

            if not data or not section.vault:
                continue

            payload = self.guild_payload(guild, data)

            try:
                changed = await self._sync_scope(
                    str(guild.id), section.vault, payload, guild.name, force, result
                )
                self.last_ledger_error.pop(guild.id, None)

                if changed:
                    info = self.info[str(guild.id)]
                    prev = info.get("prev_rows")
                    delta = (
                        f" ({info['rows'] - prev:+,})"
                        if isinstance(prev, int) and prev != info["rows"] else ""
                    )
                    await self.ledger(
                        guild.id,
                        f"✅ Sync - {info['rows']:,} rows{delta} · {len(info['tables'])} tables · "
                        f"{info['size'] / 1024:.1f} KB · `{info['id']}` · verified",
                    )
                    await self.update_overview(guild)

            except (discord.HTTPException, UploadVerifyError) as exc:
                result["errors"].append(f"{guild.name}: {exc}")
                await self.ledger_error(guild.id, f"⚠️ Sync failed: {str(exc)[:200]}")

        return result

    async def _sync_scope(self, key, vault, payload, label, force, result) -> bool:
        raw = await asyncio.to_thread(canonical_bytes, payload)
        sha = hashlib.sha256(raw).hexdigest()

        if not force and sha == await self.known_hash(key, vault):
            result["unchanged"] += 1
            return False

        await self.push_snapshot(key, vault, payload, label)
        result["uploaded"] += 1
        return True

    # --------------------------------------------------------
    # RESTORE (Discord -> SQLite)
    # --------------------------------------------------------

    async def restore_all(self) -> dict:
        summary = {"restored_scopes": 0, "rows": 0, "skipped": 0, "errors": []}

        # Global first.
        if self.global_channel is not None:
            try:
                loaded = await self.load_latest(self.global_channel, None)

                if loaded:
                    payload, sid, _ = loaded
                    res = await asyncio.to_thread(apply_payload, payload, None, "replace")
                    summary["rows"] += res["restored"]
                    summary["skipped"] += res["skipped"]
                    summary["restored_scopes"] += 1
                    self.hashes["global"] = hashlib.sha256(canonical_bytes(payload)).hexdigest()

            except Exception as exc:
                logger.exception("Global restore failed.")
                summary["errors"].append(f"global: {exc}")

        for gid, section in self.sections.items():
            if not section.vault:
                continue

            try:
                loaded = await self.load_latest(section.vault, gid)

                if not loaded:
                    continue

                payload, sid, _ = loaded
                res = await asyncio.to_thread(apply_payload, payload, gid, "replace")

                summary["rows"] += res["restored"]
                summary["skipped"] += res["skipped"]
                summary["restored_scopes"] += 1
                self.hashes[str(gid)] = hashlib.sha256(canonical_bytes(payload)).hexdigest()

                note = f" ({res['skipped']} incompatible rows skipped)" if res["skipped"] else ""
                await self.ledger(gid, f"♻️ Restored {res['restored']:,} rows from snapshot `{sid}`.{note}")

            except Exception as exc:
                logger.exception("Restore failed for guild %s.", gid)
                summary["errors"].append(f"{gid}: {exc}")

        if summary["errors"]:
            raise RuntimeError(
                "Restore incomplete, syncing paused to protect your stored data: "
                + "; ".join(summary["errors"])[:500]
            )

        return summary

    async def heal(self) -> dict:
        """
        Startup self-heal. If a database file/table is missing or EMPTY locally
        but the vault holds data for it, fill it back in. Populated tables are
        never touched. Runs before the first sync so nothing wrong is uploaded.
        """
        summary = {"rows": 0, "scopes": 0, "skipped": 0, "errors": []}

        guild_data, global_data = await asyncio.to_thread(collect_sources)

        targets: list[tuple[int | None, discord.TextChannel, str, dict | None]] = []

        if self.global_channel is not None:
            has_global = bool(global_data["databases"] or global_data["files"])
            targets.append((None, self.global_channel, "global", global_data if has_global else None))

        for gid, section in self.sections.items():
            guild = self.bot.get_guild(gid)

            if section.vault is None or guild is None:
                continue

            data = guild_data.get(gid)
            targets.append((gid, section.vault, str(gid), self.guild_payload(guild, data) if data else None))

        for gid, vault, key, local in targets:
            try:
                # Cheap pre-check: identical to the stored snapshot -> nothing to heal.
                if local is not None:
                    local_sha = hashlib.sha256(await asyncio.to_thread(canonical_bytes, local)).hexdigest()

                    if local_sha == await self.known_hash(key, vault):
                        continue

                loaded = await self.load_latest(vault, gid)

                if not loaded:
                    continue

                payload, sid, _ = loaded
                res = await asyncio.to_thread(apply_payload, payload, gid, "fill")

                if res["restored"] or res["skipped"]:
                    summary["rows"] += res["restored"]
                    summary["skipped"] += res["skipped"]
                    summary["scopes"] += 1

                    if gid is not None:
                        await self.ledger(
                            gid,
                            f"🩹 Self-heal restored {res['restored']:,} rows into empty tables "
                            f"({', '.join(res['tables'][:4])}) from snapshot `{sid}`.",
                        )

            except Exception as exc:
                logger.exception("Self-heal failed for %s.", key)
                summary["errors"].append(f"{key}: {exc}")

        if summary["errors"]:
            raise RuntimeError(
                "Self-heal incomplete, syncing paused to protect your stored data: "
                + "; ".join(summary["errors"])[:500]
            )

        if summary["rows"]:
            logger.warning("Self-heal restored %s rows from the data centre.", summary["rows"])

        return summary

    # --------------------------------------------------------
    # VERIFY (live data vs. latest snapshot)
    # --------------------------------------------------------

    async def verify_all(self) -> list[tuple[str, str, str]]:
        guild_data, global_data = await asyncio.to_thread(collect_sources)

        scopes: list[tuple[str, int | None, discord.TextChannel, dict | None]] = []

        if self.global_channel is not None:
            scopes.append(("Global data", None, self.global_channel, global_data))

        for gid, section in self.sections.items():
            if section.vault is None:
                continue

            guild = self.bot.get_guild(gid)
            scopes.append((guild.name if guild else str(gid), gid, section.vault, guild_data.get(gid)))

        report: list[tuple[str, str, str]] = []

        for name, gid, vault, local in scopes:
            try:
                loaded = await self.load_latest(vault, gid)
            except Exception as exc:
                report.append((name, "❌", f"could not read the vault: {str(exc)[:80]}"))
                continue

            if not loaded:
                report.append((name, "⚪", "no snapshot stored yet"))
                continue

            payload, sid, _ = loaded
            remote_fp = await asyncio.to_thread(table_fingerprints, payload)
            local_fp = await asyncio.to_thread(
                table_fingerprints, local or {"databases": {}}
            )

            differing = sorted(
                key for key in set(remote_fp) | set(local_fp)
                if remote_fp.get(key) != local_fp.get(key)
            )

            if not differing:
                report.append((name, "✅", f"checksums valid · identical to live data · `{sid}`"))
            else:
                shown = ", ".join(differing[:3]) + (" …" if len(differing) > 3 else "")
                report.append((
                    name, "🟡",
                    f"checksums valid · {len(differing)} table(s) changed since snapshot "
                    f"({shown}) · `{sid}`",
                ))

        return report

    # --------------------------------------------------------
    # BOOTSTRAP (build structure -> restore if fresh -> first sync)
    # --------------------------------------------------------

    async def bootstrap(self, centre: discord.Guild, progress=None) -> dict:
        build = await self.build_all(centre, progress)
        report = {"build": build, "restore": None, "sync": None}

        if not self.state.get("initialised"):
            # Never sync before restoring, or an empty disk would overwrite the vault.
            report["restore"] = await self.restore_all()

        self.state["initialised"] = True
        self.state["centre_guild_id"] = centre.id
        self.state["version"] = 2
        await asyncio.to_thread(save_state, self.state)

        self.healed = True
        report["sync"] = await self.sync_all(force=False, locked=True)

        for guild in self.bot.guilds:
            await self.update_overview(guild)

        await self.update_global_overview()
        self.overviews_refreshed = True

        return report

    # --------------------------------------------------------
    # EVENTS
    # --------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild):
        if not self.state.get("initialised") or not self.all_centres():
            return

        async with self.lock:
            try:
                await self.ensure_section(guild)
                await self.update_overview(guild)
            except discord.HTTPException:
                logger.exception("Could not create data centre section for %s.", guild.id)

    @commands.Cog.listener()
    async def on_guild_update(self, before: discord.Guild, after: discord.Guild):
        if before.name == after.name or not self.all_centres():
            return

        section = self.sections.get(after.id)

        if not section or not section.vault or not section.vault.category:
            return

        try:
            await section.vault.category.edit(
                name=f"{GUILD_CATEGORY_PREFIX}{after.name}"[:100],
                reason="Server renamed",
            )
            await self.update_overview(after)
        except discord.HTTPException:
            logger.warning("Could not rename data centre category for %s.", after.id)


# ============================================================
# COMMANDS  (ALL OWNER ONLY)
# ============================================================
#
# Setting up the data centre (what used to be /set data centre) now lives
# only in the Vexor Dashboard's owner-only Data Centre page, which calls
# this same cog's bootstrap()/record_result() under the hood - see
# dashboard/server.py's api_owner_datacentre_setup. Nothing about how the
# data centre itself works changed, only how setup is triggered.

dc_group = app_commands.Group(
    name="datacentre",
    description="Owner-only data centre tools.",
    guild_only=True,
    default_permissions=discord.Permissions(administrator=True),
)

REQUIRED_CENTRE_PERMS = (
    "view_channel",
    "manage_channels",
    "send_messages",
    "embed_links",
    "attach_files",
    "read_message_history",
)


async def get_cog(interaction: discord.Interaction) -> DataCentre | None:
    cog: DataCentre | None = interaction.client.get_cog("DataCentre")

    if cog is None:
        await interaction.response.send_message(
            "The data centre module is not loaded.", ephemeral=True
        )

    return cog


@dc_group.command(
    name="status",
    description="Show data centre health and snapshot freshness (bot owner only).",
)
async def dc_status(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return

    cog = await get_cog(interaction)

    if cog is None:
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    emoji, label = HEALTH.get(cog.health["status"], HEALTH["starting"])
    color = {"ok": SUCCESS, "degraded": WARNING, "error": DANGER}.get(cog.health["status"], COLOR)

    e = embed("📡 Data Centre Status", None, color)

    health_text = f"{emoji} **{label}**"

    if cog.health["detail"]:
        health_text += f"\n{cog.health['detail'][:300]}"

    e.add_field(name="Health", value=health_text, inline=False)

    centre = cog.centre
    e.add_field(
        name="Data centre",
        value=f"**{centre.name}**\n`{centre.id}`" if centre else "Not configured",
        inline=True,
    )
    e.add_field(
        name="Schedule",
        value=(
            f"Every **{INTERVAL_MINUTES} min**\n"
            f"Retention: {cog.retention_text()}"
        ),
        inline=True,
    )

    overflow_ids = cog.overflow_centre_ids()

    if overflow_ids:
        lines = []

        for gid in overflow_ids:
            guild = interaction.client.get_guild(gid)

            if guild is None:
                lines.append(f"⚪ `{gid}` - not in this server anymore")
                continue

            used = len(guild.channels)
            full = not cog.centre_has_room(guild)
            lines.append(
                f"{'🔴' if full else '🟢'} **{guild.name}** - {used}/{DISCORD_CHANNEL_HARD_CAP} channels"
                f"{' (full)' if full else ''}"
            )

        e.add_field(name="Overflow servers", value="\n".join(lines), inline=False)

    timing = []

    if cog.health["last_cycle_at"]:
        took = f" ({cog.health['duration']:.1f}s)" if cog.health["duration"] else ""
        timing.append(f"Last cycle: {fmt_ts(cog.health['last_cycle_at'])}{took}")

    if cog.health["last_ok_at"]:
        timing.append(f"Last healthy: {fmt_ts(cog.health['last_ok_at'])}")

    if cog.health["next_at"]:
        timing.append(f"Next cycle: {fmt_ts(cog.health['next_at'])}")

    e.add_field(name="Timing", value="\n".join(timing) or "No cycle has finished yet.", inline=False)

    report = await asyncio.to_thread(local_db_report)
    lines = []

    for name, info in report.items():
        if not info["exists"]:
            lines.append(f"⚪ `{name}` - not created yet")
        elif info.get("problem"):
            lines.append(f"🔴 `{name}` - **{info['problem'][:60]}**")
        else:
            lines.append(
                f"🟢 `{name}` - {info['size'] / 1024:.1f} KB · {info.get('tables', 0)} tables · integrity OK"
            )

    e.add_field(name="Local databases", value="\n".join(lines), inline=False)

    tracked = len(cog.sections)
    fresh = []

    for gid in cog.sections:
        info = cog.info.get(str(gid))

        if info:
            guild = interaction.client.get_guild(gid)
            fresh.append((info["at"], guild.name if guild else str(gid), info))

    fresh.sort()
    snapshot_lines = [
        f"• **{name[:28]}** - {fmt_ts(at)}"
        + (f" · {info['rows']:,} rows" if info.get("rows") is not None else "")
        for at, name, info in fresh[:8]
    ]

    e.add_field(
        name=f"Snapshots ({len(fresh)}/{tracked} servers)",
        value="\n".join(snapshot_lines) or "No snapshots recorded in this session yet.",
        inline=False,
    )

    await interaction.edit_original_response(embed=e)


@dc_group.command(
    name="sync",
    description="Force a data centre sync right now (bot owner only).",
)
@app_commands.describe(force="Upload fresh snapshots even if nothing changed")
async def dc_sync(interaction: discord.Interaction, force: bool = False):
    if not await require_owner(interaction):
        return

    cog = await get_cog(interaction)

    if cog is None:
        return

    if cog.centre is None:
        return await interaction.response.send_message(
            "No data centre is configured yet. Set one up from the Dashboard first.", ephemeral=True
        )

    if cog.lock.locked():
        return await interaction.response.send_message(
            "A data centre sync is already running. Try again in a minute.", ephemeral=True
        )

    await interaction.response.defer(ephemeral=True, thinking=True)

    started = time.time()

    try:
        async with cog.lock:
            result = await cog.sync_all(force=force, locked=True)
            cog.record_result(result)

    except Exception as exc:
        logger.exception("/datacentre sync failed.")
        return await interaction.edit_original_response(
            embed=embed("Sync Failed", str(exc)[:1500], DANGER)
        )

    e = embed(
        "Sync Complete" if not result["errors"] else "Sync Finished With Problems",
        None,
        SUCCESS if not result["errors"] else WARNING,
    )
    e.add_field(name="Uploaded", value=str(result["uploaded"]), inline=True)
    e.add_field(name="Unchanged", value=str(result["unchanged"]), inline=True)
    e.add_field(name="Time", value=f"{time.time() - started:.1f}s", inline=True)

    if result["errors"]:
        e.add_field(name="Problems", value="\n".join(result["errors"])[:1000], inline=False)

    await interaction.edit_original_response(embed=e)


@dc_group.command(
    name="verify",
    description="Check snapshot checksums and compare them with live data (bot owner only).",
)
async def dc_verify(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return

    cog = await get_cog(interaction)

    if cog is None:
        return

    if cog.centre is None:
        return await interaction.response.send_message(
            "No data centre is configured yet. Set one up from the Dashboard first.", ephemeral=True
        )

    if cog.lock.locked():
        return await interaction.response.send_message(
            "A data centre sync is running. Try again in a minute.", ephemeral=True
        )

    await interaction.response.defer(ephemeral=True, thinking=True)

    try:
        async with cog.lock:
            report = await cog.verify_all()

    except SourceIntegrityError as exc:
        return await interaction.edit_original_response(
            embed=embed("Verification Blocked", f"A local database failed its integrity check:\n{exc}", DANGER)
        )

    except Exception as exc:
        logger.exception("/datacentre verify failed.")
        return await interaction.edit_original_response(
            embed=embed("Verification Failed", str(exc)[:1500], DANGER)
        )

    bad = sum(1 for _, mark, _ in report if mark == "❌")
    drift = sum(1 for _, mark, _ in report if mark == "🟡")
    good = sum(1 for _, mark, _ in report if mark == "✅")

    e = embed(
        "🔍 Data Centre Verification",
        f"✅ **{good}** identical  ·  🟡 **{drift}** changed since last sync  ·  ❌ **{bad}** problems",
        DANGER if bad else (WARNING if drift else SUCCESS),
    )

    text = "\n".join(f"{mark} **{name[:30]}** - {detail}" for name, mark, detail in report)

    if len(text) > 3900:
        text = text[:3900] + "\n…"

    e.description = (e.description or "") + "\n\n" + (text or "No scopes to verify.")
    e.add_field(
        name="What this means",
        value=(
            "🟡 is normal when data changed since the last sync; the next cycle uploads it. "
            "Checksums are valid for every ✅ and 🟡 entry."
        ),
        inline=False,
    )

    await interaction.edit_original_response(embed=e)


# ============================================================
# EXTENSION ENTRY POINTS
# ============================================================

async def setup(bot: commands.Bot):
    await bot.add_cog(DataCentre(bot))
    bot.tree.add_command(dc_group, override=True)


async def teardown(bot: commands.Bot):
    bot.tree.remove_command("datacentre")
