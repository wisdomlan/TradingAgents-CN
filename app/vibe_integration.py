"""Vibe-Trading sub-application integration for TradingAgents-CN.

Vibe-Trading is vendored under ``vibe/agent`` (Python/FastAPI backend) and
``vibe/frontend`` (React SPA).  This module exposes helpers to:

* configure the Vibe runtime directory and ``sys.path`` before importing it;
* mount the Vibe FastAPI sub-app under ``/vibe`` on the main application;
* serve the built Vibe SPA from the sub-app root;
* drive the Vibe sub-app lifespan from the main FastAPI lifespan.

The integration is intentionally best-effort: a missing optional dependency or
an unbuilt frontend must not prevent the TradingAgents-CN backend from starting.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

VIBE_MOUNT_PREFIX = "/vibe"

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_VIBE_AGENT_DIR = _PROJECT_ROOT / "vibe" / "agent"
_VIBE_DIST_DIR = _PROJECT_ROOT / "vibe" / "frontend" / "dist"
_DEFAULT_VIBE_HOME = _PROJECT_ROOT / "data" / "vibe-trading"

_vibe_app: Any = None
_spa_attached = False
_mount_checked = False


def configure_vibe_environment() -> Path:
    """Set ``VIBE_TRADING_HOME`` (defaulting under ``data/``) and sys.path.

    Vibe resolves its runtime directories at import time, so this must run
    before ``api_server`` / ``src.api.helpers`` are imported.
    """
    home = os.environ.get("VIBE_TRADING_HOME", "").strip()
    if not home:
        try:
            _DEFAULT_VIBE_HOME.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # pragma: no cover - readonly deployments
            logger.warning("Unable to create Vibe runtime directory %s: %s", _DEFAULT_VIBE_HOME, exc)
        os.environ["VIBE_TRADING_HOME"] = str(_DEFAULT_VIBE_HOME)
        home = str(_DEFAULT_VIBE_HOME)
    agent_dir = str(_VIBE_AGENT_DIR)
    if _VIBE_AGENT_DIR.is_dir() and agent_dir not in sys.path:
        # Vibe imports ``src.*`` and ``backtest.*`` at top level.  Insert right
        # after the project root so Vibe's generic names never shadow the host
        # app's packages (notably ``cli``); project root stays first.
        insert_at = len(sys.path)
        try:
            root_resolved = str(_PROJECT_ROOT)
            for index, entry in enumerate(sys.path):
                entry_path = entry or os.getcwd()
                if os.path.abspath(entry_path) == root_resolved:
                    insert_at = index + 1
                    break
        except Exception:  # pragma: no cover - defensive sys.path handling
            insert_at = len(sys.path)
        sys.path.insert(insert_at, agent_dir)
    return Path(home).expanduser()


def _attach_spa(vibe_app: Any) -> bool:
    """Mount the built Vibe SPA at the sub-app root (after API routes)."""
    global _spa_attached
    if _spa_attached:
        return True
    if not (_VIBE_DIST_DIR / "index.html").is_file():
        logger.warning(
            "Vibe-Trading frontend build not found at %s; /vibe will serve API routes only",
            _VIBE_DIST_DIR,
        )
        return False
    try:
        from src.api.spa import SPAStaticFiles

        vibe_app.mount(
            "/",
            SPAStaticFiles(directory=str(_VIBE_DIST_DIR), html=True),
            name="vibe-spa",
        )
        _spa_attached = True
        logger.info("Vibe-Trading SPA mounted from %s", _VIBE_DIST_DIR)
        return True
    except Exception:
        logger.exception("Failed to mount Vibe-Trading SPA static files")
        return False


def get_vibe_app() -> Any:
    """Import and return the Vibe-Trading FastAPI application (cached)."""
    global _vibe_app
    if _vibe_app is not None:
        return _vibe_app
    configure_vibe_environment()
    import api_server  # type: ignore[import-not-found]

    _vibe_app = api_server.app
    _attach_spa(_vibe_app)
    return _vibe_app


def mount_vibe(host_app: Any, prefix: str = VIBE_MOUNT_PREFIX) -> Optional[Any]:
    """Mount the Vibe sub-app on *host_app* at *prefix* (idempotent).

    Returns the Vibe app when mounted, or ``None`` if it could not be loaded.
    """
    global _mount_checked
    try:
        from starlette.routing import Mount

        for route in host_app.router.routes:
            if isinstance(route, Mount) and getattr(route, "path", "") == prefix:
                _mount_checked = True
                return get_vibe_app()
        vibe_app = get_vibe_app()
        host_app.mount(prefix, vibe_app, name="vibe-trading")
        _mount_checked = True
        logger.info("Vibe-Trading mounted at %s", prefix)
        return vibe_app
    except Exception:
        logger.exception("Vibe-Trading integration failed; continuing without /vibe mount")
        return None


class VibeLifespan:
    """Handle for an entered Vibe sub-app lifespan context."""

    def __init__(self, context: Any) -> None:
        self._context = context
        self._entered = True

    async def stop(self) -> None:
        if not self._entered:
            return
        self._entered = False
        context, self._context = self._context, None
        try:
            await context.__aexit__(None, None, None)
        except Exception:
            logger.exception("Error while shutting down Vibe-Trading sub-application")


async def start_vibe_lifespan(host_app: Any = None) -> Optional[VibeLifespan]:
    """Enter the Vibe sub-app lifespan, logging failures without blocking startup."""
    try:
        if host_app is not None and not _mount_checked:
            mount_vibe(host_app)
        vibe_app = get_vibe_app()
        import api_server  # type: ignore[import-not-found]

        context = api_server._lifespan(vibe_app)
        await context.__aenter__()
        return VibeLifespan(context)
    except Exception:
        logger.exception("Vibe-Trading lifespan startup failed; continuing without Vibe background services")
        return None


async def stop_vibe_lifespan(handle: Optional[VibeLifespan]) -> None:
    """Exit the Vibe sub-app lifespan if it was started."""
    if handle is not None:
        await handle.stop()
