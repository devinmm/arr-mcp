"""
arr-mcp: one remote MCP server for Radarr and Sonarr.

Each service is enabled by setting its API key. Configuration is via environment
variables (see .env.example).
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import radarr, sonarr
from .core import READ_ONLY, ArrService, env

# --------------------------------------------------------------------------- #
# Configuration (unprefixed DEFAULT_* names are kept for older .env files)
# --------------------------------------------------------------------------- #

RADARR = ArrService(
    "Radarr",
    url=env("RADARR_URL", default="http://host.docker.internal:7878"),
    api_key=env("RADARR_API_KEY"),
    default_quality_profile=env("RADARR_DEFAULT_QUALITY_PROFILE", "DEFAULT_QUALITY_PROFILE"),
    default_root_folder=env("RADARR_DEFAULT_ROOT_FOLDER", "DEFAULT_ROOT_FOLDER"),
)
RADARR_AVAILABILITY = env(
    "RADARR_DEFAULT_MINIMUM_AVAILABILITY", "DEFAULT_MINIMUM_AVAILABILITY", default="released"
)

SONARR = ArrService(
    "Sonarr",
    url=env("SONARR_URL", default="http://host.docker.internal:8989"),
    api_key=env("SONARR_API_KEY"),
    default_quality_profile=env("SONARR_DEFAULT_QUALITY_PROFILE"),
    default_root_folder=env("SONARR_DEFAULT_ROOT_FOLDER"),
)
SONARR_MONITOR = env("SONARR_DEFAULT_MONITOR", default="all")

MCP_SECRET_PATH = env("MCP_SECRET_PATH").strip("/")
PORT = int(env("PORT", default="8000"))
LOG_LEVEL = env("LOG_LEVEL", default="INFO").upper()

log = logging.getLogger("arr-mcp")


def _instructions() -> str:
    parts = ["Tools for the user's self-hosted media server."]
    if RADARR.enabled:
        parts.append(
            "Movies (Radarr): call search_movies, pick the result whose title and year match, "
            "then add_movie with its tmdb_id. get_movie_status answers 'do I have X' and "
            "'has X downloaded yet'."
        )
    if SONARR.enabled:
        parts.append(
            "TV (Sonarr): call search_series, then add_series with its tvdb_id. "
            f"New series default to monitor='{SONARR_MONITOR}'; if the user only wants new "
            "episodes use 'future', or 'firstSeason' to try a show. get_series_status shows "
            "episodes per season and the next air date."
        )
    parts.append(
        "If several results are plausible (remakes, reboots, same-name titles), ask the user "
        "which one before adding. get_download_queue shows what's downloading now. "
        "Sizes are decimal GB; air times are UTC."
    )
    return " ".join(parts)


mcp = MCPServer(name="arr", title="Radarr & Sonarr", version="2.0.0", instructions=_instructions())

if RADARR.enabled:
    radarr.register(mcp, RADARR, RADARR_AVAILABILITY)
if SONARR.enabled:
    sonarr.register(mcp, SONARR, SONARR_MONITOR)


@mcp.tool(annotations=READ_ONLY)
async def get_download_queue(limit: int = 20, service: str = "all") -> dict:
    """List what's downloading or importing right now, with progress, time left, and
    warnings. Covers movies (Radarr) and TV (Sonarr); season packs count as one item.
    service: all, radarr, or sonarr."""
    limit = max(1, min(limit, 50))
    service = service.strip().lower()
    if service not in ("all", "radarr", "sonarr"):
        raise ToolError("service must be all, radarr, or sonarr")

    jobs = {}
    if service in ("all", "radarr") and RADARR.enabled:
        jobs["radarr"] = radarr.fetch_queue(RADARR, limit)
    if service in ("all", "sonarr") and SONARR.enabled:
        jobs["sonarr"] = sonarr.fetch_queue(SONARR, limit)
    if not jobs:
        raise ToolError(f"{service.title()} isn't configured on this server.")

    results = await asyncio.gather(*jobs.values(), return_exceptions=True)
    out: dict = {}
    for name, result in zip(jobs, results):
        out[name] = {"error": str(result)} if isinstance(result, Exception) else result
    return out


# --------------------------------------------------------------------------- #
# HTTP app
# --------------------------------------------------------------------------- #


async def health(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "radarr": RADARR.enabled, "sonarr": SONARR.enabled})


def build_app():
    app = mcp.streamable_http_app(
        streamable_http_path=f"/{MCP_SECRET_PATH}/mcp",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
        # Host filtering is done by Traefik; DNS-rebinding checks are for localhost servers.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    app.router.routes.append(Route("/health", health))
    return app


def main() -> None:
    logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    problems = []
    if not (RADARR.enabled or SONARR.enabled):
        problems.append("Set RADARR_API_KEY and/or SONARR_API_KEY")
    if len(MCP_SECRET_PATH) < 24 or not re.fullmatch(r"[A-Za-z0-9_-]+", MCP_SECRET_PATH):
        problems.append(
            "MCP_SECRET_PATH must be 24+ URL-safe characters (generate one: openssl rand -hex 24)"
        )
    if RADARR_AVAILABILITY.lower() not in {v.lower() for v in radarr.AVAILABILITY_VALUES}:
        problems.append(f"RADARR_DEFAULT_MINIMUM_AVAILABILITY must be one of {radarr.AVAILABILITY_VALUES}")
    if SONARR_MONITOR.lower() not in {v.lower() for v in sonarr.MONITOR_VALUES}:
        problems.append(f"SONARR_DEFAULT_MONITOR must be one of {sonarr.MONITOR_VALUES}")
    if problems:
        for p in problems:
            log.error(p)
        sys.exit(1)

    enabled = [s for s in (RADARR, SONARR) if s.enabled]
    log.info(
        "arr-mcp listening on :%d — %s",
        PORT,
        ", ".join(f"{s.name} at {s.url}" for s in enabled),
    )
    # access_log is off so the secret path never lands in logs.
    uvicorn.run(
        build_app(),
        host="0.0.0.0",
        port=PORT,
        access_log=False,
        log_level="warning",
        proxy_headers=True,
        forwarded_allow_ips="*",
    )
