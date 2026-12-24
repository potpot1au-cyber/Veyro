"""Rules & Guidelines: a dashboard page that posts the server rules to a channel.

Add-on in the same style as landing.py: it wraps Dashboard.build_app to add two
routes. Settings live in the bot's existing database.
"""
import asyncio
import json

import discord
from aiohttp import web

from . import server as _s

TITLE = "📜 Server Rules"
NOTICE = (
    "**Important Notice:**\n"
    "Failure to follow these rules may result in warnings, mutes, kicks, or bans "
    "depending on the severity of the violation.\n\n"
    "By remaining in this server, you agree to follow these rules."
)
MAX_RULES = 25
MAX_TITLE = 100
MAX_TEXT = 500
MAX_TOTAL = 5800  # Discord allows 6000 characters of embed text per message

DEFAULT_RULES = [
    ("Respect Everyone", "Treat all members with respect. Harassment, bullying, and discrimination are prohibited."),
    ("No Spamming", "Avoid flooding chats with repeated messages, emojis, or unnecessary mentions."),
    ("No Advertising", "Advertising other servers, products, or services without staff permission is prohibited."),
    ("No NSFW Content", "Keep all conversations and shared content appropriate for everyone."),
    ("No Excessive Toxicity", "Avoid unnecessary arguments, insults, and disruptive behavior."),
    ("Follow Discord ToS", "All members must follow Discord's Terms of Service and Community Guidelines."),
    ("No Malicious Links", "Sharing scams, phishing links, viruses, or suspicious downloads is prohibited."),
    ("Respect Staff Decisions", "Listen to moderators and follow their instructions. If you disagree, appeal respectfully."),
    ("No Impersonation", "Do not impersonate staff, server members, or other individuals."),
    ("Use Channels Properly", "Keep conversations in their appropriate channels and follow channel-specific guidelines."),
    ("No Raiding or Disruptions", "Organizing raids, mass mentions, or intentionally disrupting the server is prohibited."),
    ("No Rule Evasion", "Do not use alternate accounts or other methods to bypass punishments."),
]

_locks = {}


def _row(dash, guild_id):
    dash.db.execute("""
        CREATE TABLE IF NOT EXISTS dashboard_rules (
            guild_id INTEGER PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 0,
            channel_id INTEGER,
            message_id INTEGER,
            message_channel_id INTEGER,
            rules TEXT NOT NULL
        )
    """)
    return dash.db.execute(
        "SELECT * FROM dashboard_rules WHERE guild_id = ?", (guild_id,)
    ).fetchone()


def clean_rules(value):
    if not isinstance(value, list) or len(value) > MAX_RULES:
        raise _s.ApiError(400, f"Use no more than {MAX_RULES} rules.")
    rules = []
    for number, item in enumerate(value, 1):
        if not isinstance(item, dict):
            raise _s.ApiError(400, f"Rule {number} is invalid.")
        title, text = item.get("title"), item.get("text")
        if not isinstance(title, str) or not isinstance(text, str) or not title.strip() or not text.strip():
            raise _s.ApiError(400, f"Rule {number} needs a title and a description.")
        title, text = title.strip(), text.strip()
        if len(title) > MAX_TITLE or len(text) > MAX_TEXT:
            raise _s.ApiError(400, f"Rule {number} is too long.")
        rules.append({"title": title, "text": text})
    if sum(map(len, build_pages(rules))) + len(TITLE) > MAX_TOTAL:
        raise _s.ApiError(400, "The rules are too long for one Discord message. Shorten or remove some.")
    return rules


def build_pages(rules):
    """Split the message into embed descriptions of at most 4096 characters."""
    blocks = [f"**{n}. {r['title']}**\n{r['text']}" for n, r in enumerate(rules, 1)]
    pages = [""]
    for block in blocks + [NOTICE]:
        joined = f"{pages[-1]}\n\n{block}" if pages[-1] else block
        if len(joined) <= 4096:
            pages[-1] = joined
        else:
            pages.append(block)
    return pages


def build_embeds(rules):
    embeds = [discord.Embed(description=page, color=0x5865F2) for page in build_pages(rules)]
    embeds[0].title = TITLE
    return embeds


async def publish(guild, channel, row, rules):
    """Edit the posted message, or send a new one. Returns the message id."""
    embeds = build_embeds(rules)
    old_id = row["message_id"] if row else None
    old_channel_id = row["message_channel_id"] if row else None
    try:
        if old_id and old_channel_id == channel.id:
            try:
                await channel.get_partial_message(old_id).edit(embeds=embeds)
                return old_id
            except discord.NotFound:
                pass  # someone deleted it: post again
        message = await channel.send(embeds=embeds)
    except discord.Forbidden:
        raise _s.ApiError(400, f"I can't post in #{channel.name}. Check my channel permissions.")
    except discord.HTTPException:
        raise _s.ApiError(400, "Discord rejected the rules message. Try again shortly.")

    old_channel = guild.get_channel(old_channel_id) if old_channel_id else None
    if old_id and old_channel and old_channel.id != channel.id:
        try:
            await old_channel.get_partial_message(old_id).delete()
        except discord.HTTPException:
            pass
    return message.id


def payload(dash, guild):
    row = _row(dash, guild.id)
    channel_id = row["channel_id"] if row else None
    channel = guild.get_channel(channel_id) if channel_id else None
    warning = None
    if channel_id and channel is None:
        warning = "The saved rules channel no longer exists. Choose another one."
    elif channel is not None:
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            warning = f"I need View Channel, Send Messages and Embed Links in #{channel.name}."
    return {
        "enabled": bool(row and row["enabled"]),
        "channel": str(channel.id) if channel else None,
        "rules": json.loads(row["rules"]) if row else [{"title": a, "text": b} for a, b in DEFAULT_RULES],
        "channels": dash.channels_payload(guild),
        "title": TITLE,
        "notice": NOTICE,
        "max_rules": MAX_RULES,
        "warning": warning,
    }


async def save(dash, request, guild):
    data = await dash.body(request)
    enabled = _s.v_bool(data.get("enabled"), "Enabled")
    rules = clean_rules(data.get("rules"))
    async with _locks.setdefault(guild.id, asyncio.Lock()):
        row = _row(dash, guild.id)
        channel = dash.text_channel(guild, data.get("channel"), "Rules channel", need_send=enabled)
        message_id = row["message_id"] if row else None
        message_channel_id = row["message_channel_id"] if row else None
        if enabled:
            if channel is None:
                raise _s.ApiError(400, "Choose a rules channel first.")
            if not rules:
                raise _s.ApiError(400, "Add at least one rule first.")
            message_id = await publish(guild, channel, row, rules)
            message_channel_id = channel.id
        dash.db.execute(
            "INSERT OR REPLACE INTO dashboard_rules "
            "(guild_id, enabled, channel_id, message_id, message_channel_id, rules) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (guild.id, int(enabled), channel.id if channel else None,
             message_id, message_channel_id, json.dumps(rules)),
        )
        dash.db.commit()
    dash.audit(request, guild, "rules.update", f"enabled={enabled}, rules={len(rules)}")
    return payload(dash, guild)


_orig_build_app = _s.Dashboard.build_app


def _build_app(self):
    app = _orig_build_app(self)

    async def get_rules(request):
        guild = await self.guild_for(request, admin_only=True, section="rules")
        return web.json_response(payload(self, guild))

    async def save_rules(request):
        guild = await self.guild_for(request, admin_only=True, section="rules")
        return web.json_response(await save(self, request, guild))

    path = f"{_s.API_PREFIX}/guilds/{{gid}}/rules"
    app.router.add_get(path, get_rules)
    app.router.add_post(path, save_rules)
    return app


_s.Dashboard.build_app = _build_app
