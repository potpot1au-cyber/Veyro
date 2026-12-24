from .server import start_dashboard
from . import landing  # noqa: F401  (serves the landing page at "/" and /api/public-stats)
from . import rules_dashboard  # noqa: F401  (adds the Rules & Guidelines API)

__all__ = ["start_dashboard"]
