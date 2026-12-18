"""Serves the public Veyro landing page at "/" and a read-only public stats endpoint.

This is a small add-on: it wraps two methods of the existing Dashboard class and
changes nothing else. Dashboard auth, /dashboard/* routes and /health JSON are untouched.
"""
import time
from pathlib import Path

from aiohttp import web

from . import server as _s

_START = time.time()
_PAGE = Path(__file__).resolve().parent.parent / "website" / "index.html"

_orig_health = _s.Dashboard.health
_orig_build_app = _s.Dashboard.build_app


async def _health(self, request):
    # Browsers asking for HTML at "/" get the landing page; health checks and
    # /health keep getting the original JSON response.
    if request.path == "/" and "text/html" in request.headers.get("Accept", "") and _PAGE.is_file():
        resp = web.FileResponse(_PAGE)
        resp.headers["Cache-Control"] = "no-cache"
        return resp
    return await _orig_health(self, request)


def _fmt_uptime(seconds):
    d, r = divmod(int(seconds), 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def _build_app(self):
    app = _orig_build_app(self)

    async def public_stats(request):
        bot = self.bot
        slash = sum(1 for _ in self._walk_slash(bot.tree.get_commands()))
        resp = web.json_response({
            "servers": len(bot.guilds),
            "members": sum(g.member_count or 0 for g in bot.guilds),
            "commands": slash + len(bot.commands),
            "uptime": _fmt_uptime(time.time() - _START),
        })
        resp.headers["Cache-Control"] = "no-store"
        return resp

    app.router.add_get("/api/public-stats", public_stats)
    return app


_s.Dashboard.health = _health
_s.Dashboard.build_app = _build_app
