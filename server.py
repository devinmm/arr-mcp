"""
Radarr MCP server
=================

Lets Claude search for movies and add them to Radarr, over MCP Streamable HTTP.

Tools: search, add, library status, download queue, re-search, and a config
check. There are deliberately no delete or edit tools.

Configuration is via environment variables (see .env.example).
"""

from __future__ import annotations

import logging
import os
import re
import sys
from typing import Any

import httpx
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

RADARR_URL = os.environ.get("RADARR_URL", "http://host.docker.internal:7878").strip().rstrip("/")
RADARR_API_KEY = os.environ.get("RADARR_API_KEY", "").strip()
MCP_SECRET_PATH = os.environ.get("MCP_SECRET_PATH", "").strip().strip("/")
DEFAULT_QUALITY_PROFILE = os.environ.get("DEFAULT_QUALITY_PROFILE", "").strip()
DEFAULT_ROOT_FOLDER = os.environ.get("DEFAULT_ROOT_FOLDER", "").strip().rstrip("/")
DEFAULT_MINIMUM_AVAILABILITY = os.environ.get("DEFAULT_MINIMUM_AVAILABILITY", "released").strip()
PORT = int(os.environ.get("PORT", "8000"))
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()

AVAILABILITY_VALUES = ("announced", "inCinemas", "released")
GB = 1000**3  # decimal gigabytes, matching what Radarr's UI shows

log = logging.getLogger("radarr-mcp")

mcp = MCPServer(
    name="radarr",
    title="Radarr",
    version="1.0.0",
    instructions=(
        "Tools for the user's Radarr movie library. To add a movie: call search_movies, "
        "pick the result whose title and year match what the user asked for, then call "
        "add_movie with its tmdb_id. If several results are plausible (remakes, same-name "
        "films), ask the user which one before adding. Use get_movie_status to answer "
        "'do I have X' or 'has X downloaded yet', and get_download_queue for what's "
        "downloading now. Sizes are in decimal GB."
    ),
)

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


# --------------------------------------------------------------------------- #
# Radarr API helpers
# --------------------------------------------------------------------------- #

_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            base_url=f"{RADARR_URL}/api/v3",
            headers={"X-Api-Key": RADARR_API_KEY, "Accept": "application/json"},
            timeout=httpx.Timeout(30.0, connect=5.0),
        )
    return _client


def _error_text(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return r.text[:300] or r.reason_phrase
    if isinstance(body, list):  # Radarr validation errors
        msgs = [e.get("errorMessage") for e in body if isinstance(e, dict) and e.get("errorMessage")]
        if msgs:
            return "; ".join(msgs)
    if isinstance(body, dict):
        return str(body.get("message") or body.get("error") or body)[:300]
    return str(body)[:300]


async def radarr(method: str, path: str, *, params: dict | None = None, json: Any = None) -> Any:
    try:
        r = await _http().request(method, path, params=params, json=json)
    except httpx.TimeoutException as e:
        raise ToolError("Radarr took too long to respond. Try again in a moment.") from e
    except httpx.TransportError as e:
        raise ToolError(
            f"Can't reach Radarr at {RADARR_URL} ({type(e).__name__}). "
            "Check that Radarr is running and reachable from the MCP container."
        ) from e
    if r.status_code == 401:
        raise ToolError("Radarr rejected the API key (401). Check RADARR_API_KEY.")
    if r.status_code >= 400:
        raise ToolError(f"Radarr returned HTTP {r.status_code}: {_error_text(r)}")
    return r.json() if r.content else None


def _gb(n: int | float | None) -> float:
    return round((n or 0) / GB, 2)


def _trim(text: str | None, n: int) -> str | None:
    if not text:
        return None
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _compact(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, [], "")}


def _rating(m: dict, source: str) -> float | None:
    return ((m.get("ratings") or {}).get(source) or {}).get("value") or None


def _lookup_summary(m: dict) -> dict:
    return _compact(
        {
            "tmdb_id": m.get("tmdbId"),
            "imdb_id": m.get("imdbId"),
            "title": m.get("title"),
            "year": m.get("year"),
            "release_status": m.get("status"),
            "runtime_min": m.get("runtime") or None,
            "genres": (m.get("genres") or [])[:4],
            "certification": m.get("certification"),
            "studio": m.get("studio"),
            "tmdb_rating": _rating(m, "tmdb"),
            "imdb_rating": _rating(m, "imdb"),
            "overview": _trim(m.get("overview"), 300),
            "in_library": bool(m.get("id")),
            "poster_url": m.get("remotePoster"),
        }
    )


def _library_summary(m: dict) -> dict:
    f = m.get("movieFile") or {}
    return _compact(
        {
            "radarr_id": m.get("id"),
            "tmdb_id": m.get("tmdbId"),
            "title": m.get("title"),
            "year": m.get("year"),
            "monitored": m.get("monitored"),
            "downloaded": bool(m.get("hasFile")),
            "file_quality": ((f.get("quality") or {}).get("quality") or {}).get("name"),
            "size_on_disk_gb": _gb(m.get("sizeOnDisk")) if m.get("hasFile") else None,
            "release_status": m.get("status"),
            "minimum_availability": m.get("minimumAvailability"),
            "is_available": m.get("isAvailable"),
            "added": (m.get("added") or "")[:10] or None,
            "path": m.get("path"),
        }
    )


def _queue_summary(q: dict) -> dict:
    size = q.get("size") or 0
    left = q.get("sizeleft") or 0
    movie = q.get("movie") or {}
    warnings = [
        msg for s in (q.get("statusMessages") or []) for msg in (s.get("messages") or []) if msg
    ]
    return _compact(
        {
            "title": movie.get("title") or q.get("title"),
            "year": movie.get("year"),
            "tmdb_id": movie.get("tmdbId"),
            "status": q.get("status"),
            "state": q.get("trackedDownloadState"),
            "health": q.get("trackedDownloadStatus"),
            "progress_pct": round(100 * (size - left) / size, 1) if size else None,
            "size_gb": _gb(size) if size else None,
            "time_left": q.get("timeleft"),
            "quality": ((q.get("quality") or {}).get("quality") or {}).get("name"),
            "download_client": q.get("downloadClient"),
            "warnings": warnings[:3],
            "error": q.get("errorMessage"),
        }
    )


async def _library_movie(tmdb_id: int) -> dict | None:
    found = await radarr("GET", "/movie", params={"tmdbId": tmdb_id})
    return found[0] if found else None


async def _resolve_quality_profile(wanted: str | None) -> dict:
    profiles = await radarr("GET", "/qualityprofile") or []
    if not profiles:
        raise ToolError("Radarr has no quality profiles configured.")
    wanted = (wanted or DEFAULT_QUALITY_PROFILE or "").strip()
    if not wanted:
        return profiles[0]
    for p in profiles:
        if str(p.get("id")) == wanted or str(p.get("name", "")).lower() == wanted.lower():
            return p
    names = ", ".join(p.get("name", "?") for p in profiles)
    raise ToolError(f"No quality profile called '{wanted}'. Available: {names}")


async def _resolve_root_folder(wanted: str | None) -> dict:
    folders = await radarr("GET", "/rootfolder") or []
    if not folders:
        raise ToolError("Radarr has no root folders configured.")
    wanted = (wanted or DEFAULT_ROOT_FOLDER or "").strip().rstrip("/")
    if not wanted:
        return folders[0]
    for f in folders:
        if str(f.get("path", "")).rstrip("/") == wanted or str(f.get("id")) == wanted:
            return f
    paths = ", ".join(f.get("path", "?") for f in folders)
    raise ToolError(f"No root folder '{wanted}'. Available: {paths}")


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #


@mcp.tool(annotations=READ_ONLY)
async def search_movies(query: str, limit: int = 8) -> dict:
    """Search for movies by title (TMDB-backed lookup via Radarr).

    Returns candidates with tmdb_id, year, ratings, overview, and whether each is
    already in the library. Accepts plain titles ("Dune 2021" works well) or exact
    IDs like "tmdb:438631" or "imdb:tt1160419".
    """
    query = query.strip()
    if not query:
        raise ToolError("query is empty")
    limit = max(1, min(limit, 20))
    results = await radarr("GET", "/movie/lookup", params={"term": query}) or []
    log.info("search_movies %r -> %d results", query, len(results))
    return {"query": query, "results": [_lookup_summary(m) for m in results[:limit]]}


@mcp.tool(annotations=WRITE)
async def add_movie(
    tmdb_id: int,
    quality_profile: str | None = None,
    root_folder: str | None = None,
    search_now: bool = True,
    monitored: bool = True,
    minimum_availability: str | None = None,
) -> dict:
    """Add a movie to Radarr by its TMDB id (get it from search_movies first).

    Uses the server's default quality profile and root folder unless given.
    quality_profile: profile name or id (see get_radarr_options).
    root_folder: root folder path (see get_radarr_options).
    search_now: start searching indexers immediately (default true).
    minimum_availability: announced, inCinemas, or released (default from config).
    If the movie is already in the library, nothing is changed and its status is returned.
    """
    existing = await _library_movie(tmdb_id)
    if existing:
        log.info("add_movie tmdb=%s -> already in library", tmdb_id)
        return {"result": "already_in_library", "movie": _library_summary(existing)}

    availability = (minimum_availability or DEFAULT_MINIMUM_AVAILABILITY).strip()
    match = {v.lower(): v for v in AVAILABILITY_VALUES}.get(availability.lower())
    if not match:
        raise ToolError(f"minimum_availability must be one of: {', '.join(AVAILABILITY_VALUES)}")

    try:
        movie = await radarr("GET", "/movie/lookup/tmdb", params={"tmdbId": tmdb_id})
    except ToolError as e:
        if "HTTP 404" not in str(e):
            raise
        movie = None
    if not movie or not movie.get("title"):
        raise ToolError(f"TMDB id {tmdb_id} wasn't found. Use search_movies to get a valid id.")

    profile = await _resolve_quality_profile(quality_profile)
    folder = await _resolve_root_folder(root_folder)

    body = dict(movie)
    body.pop("id", None)
    body.update(
        {
            "qualityProfileId": profile["id"],
            "rootFolderPath": folder["path"],
            "monitored": monitored,
            "minimumAvailability": match,
            "addOptions": {"searchForMovie": search_now, "monitor": "movieOnly"},
        }
    )
    added = await radarr("POST", "/movie", json=body)
    log.info("add_movie tmdb=%s -> added %r (%s)", tmdb_id, added.get("title"), added.get("year"))
    return {
        "result": "added",
        "searching_now": search_now,
        "quality_profile": profile.get("name"),
        "root_folder": folder.get("path"),
        "movie": _library_summary(added),
    }


@mcp.tool(annotations=READ_ONLY)
async def get_movie_status(query: str) -> dict:
    """Check whether a movie is in the library and whether it has downloaded.

    query: a title (optionally with year) or a numeric TMDB id. Includes live download
    progress for anything currently in the queue.
    """
    query = query.strip()
    if not query:
        raise ToolError("query is empty")

    if query.isdigit():
        m = await _library_movie(int(query))
        found = [m] if m else []
    else:
        candidates = await radarr("GET", "/movie/lookup", params={"term": query}) or []
        owned = [c for c in candidates if c.get("id")][:5]
        if not owned:
            others = [_lookup_summary(c) for c in candidates[:3]]
            return {"query": query, "in_library": False, "closest_matches_not_in_library": others}
        found = [m for c in owned if (m := await _library_movie(c["tmdbId"]))]

    movies = []
    for m in found:
        summary = _library_summary(m)
        if not m.get("hasFile"):
            queue = await radarr("GET", "/queue/details", params={"movieId": m["id"]}) or []
            if queue:
                summary["downloading"] = [_queue_summary(q) for q in queue]
        movies.append(summary)
    return {"query": query, "in_library": bool(movies), "movies": movies}


@mcp.tool(annotations=READ_ONLY)
async def get_download_queue(limit: int = 20) -> dict:
    """List what Radarr is currently downloading or importing, with progress and any warnings."""
    limit = max(1, min(limit, 50))
    page = await radarr(
        "GET", "/queue", params={"page": 1, "pageSize": limit, "includeMovie": "true"}
    ) or {}
    records = page.get("records") or []
    return {"total": page.get("totalRecords", len(records)), "items": [_queue_summary(q) for q in records]}


@mcp.tool(annotations=WRITE)
async def search_for_movie(tmdb_id: int) -> dict:
    """Trigger a fresh indexer search for a movie that's already in the library
    (useful when it was added but nothing has downloaded)."""
    m = await _library_movie(tmdb_id)
    if not m:
        raise ToolError("That movie isn't in the library yet. Use add_movie instead.")
    cmd = await radarr("POST", "/command", json={"name": "MoviesSearch", "movieIds": [m["id"]]}) or {}
    log.info("search_for_movie tmdb=%s -> command %s", tmdb_id, cmd.get("id"))
    return {
        "result": "search_started",
        "title": m.get("title"),
        "year": m.get("year"),
        "command_status": cmd.get("status"),
    }


@mcp.tool(annotations=READ_ONLY)
async def get_radarr_options() -> dict:
    """Show Radarr's quality profiles and root folders (with free space), the server's
    defaults, and the Radarr version. Also a quick connectivity check."""
    status = await radarr("GET", "/system/status") or {}
    profiles = await radarr("GET", "/qualityprofile") or []
    folders = await radarr("GET", "/rootfolder") or []
    return {
        "radarr_version": status.get("version"),
        "quality_profiles": [{"id": p.get("id"), "name": p.get("name")} for p in profiles],
        "root_folders": [
            _compact(
                {
                    "path": f.get("path"),
                    "free_space_gb": _gb(f.get("freeSpace")),
                    "accessible": f.get("accessible"),
                }
            )
            for f in folders
        ],
        "defaults": {
            "quality_profile": DEFAULT_QUALITY_PROFILE or (profiles[0]["name"] if profiles else None),
            "root_folder": DEFAULT_ROOT_FOLDER or (folders[0]["path"] if folders else None),
            "minimum_availability": DEFAULT_MINIMUM_AVAILABILITY,
        },
    }


# --------------------------------------------------------------------------- #
# HTTP app
# --------------------------------------------------------------------------- #


async def health(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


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
    if not RADARR_API_KEY:
        problems.append("RADARR_API_KEY is not set")
    if len(MCP_SECRET_PATH) < 24 or not re.fullmatch(r"[A-Za-z0-9_-]+", MCP_SECRET_PATH):
        problems.append(
            "MCP_SECRET_PATH must be 24+ URL-safe characters (generate one: openssl rand -hex 24)"
        )
    if DEFAULT_MINIMUM_AVAILABILITY.lower() not in {v.lower() for v in AVAILABILITY_VALUES}:
        problems.append(f"DEFAULT_MINIMUM_AVAILABILITY must be one of {AVAILABILITY_VALUES}")
    if problems:
        for p in problems:
            log.error(p)
        sys.exit(1)

    log.info("Radarr MCP listening on :%d, Radarr at %s", PORT, RADARR_URL)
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


if __name__ == "__main__":
    main()
