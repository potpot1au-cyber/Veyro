from .server import start_dashboard
from . import landing  # noqa: F401  (serves the landing page at "/" and /api/public-stats)

__all__ = ["start_dashboard"]
