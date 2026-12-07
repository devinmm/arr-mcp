"""Radarr (movies) tools."""

from __future__ import annotations

import logging

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .core import READ_ONLY, WRITE, ArrService, compact, date_only, gb, quality_name, queue_base, trim

log = logging.getLogger("arr-mcp.radarr")

AVAILABILITY_VALUES = ("announced", "inCinemas", "released")


def _rating(m: dict, source: str) -> float | None:
    return ((m.get("ratings") or {}).get(source) or {}).get("value") or None


def lookup_summary(m: dict) -> dict:
    return compact(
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
            "overview": trim(m.get("overview"), 300),
            "in_library": bool(m.get("id")),
            "poster_url": m.get("remotePoster"),
        }
    )


def library_summary(m: dict) -> dict:
    return compact(
        {
            "radarr_id": m.get("id"),
            "tmdb_id": m.get("tmdbId"),
            "title": m.get("title"),
            "year": m.get("year"),
            "monitored": m.get("monitored"),
            "downloaded": bool(m.get("hasFile")),
            "file_quality": quality_name(m.get("movieFile")),
            "size_on_disk_gb": gb(m.get("sizeOnDisk")) if m.get("hasFile") else None,
            "release_status": m.get("status"),
            "minimum_availability": m.get("minimumAvailability"),
            "is_available": m.get("isAvailable"),
            "added": date_only(m.get("added")),
            "path": m.get("path"),
        }
    )


def queue_summary(q: dict) -> dict:
    movie = q.get("movie") or {}
    return compact(
        {
            "title": movie.get("title") or q.get("title"),
            "year": movie.get("year"),
            "tmdb_id": movie.get("tmdbId"),
            **queue_base(q),
        }
    )


async def fetch_queue(svc: ArrService, limit: int) -> dict:
    page = await svc.get("/queue", page=1, pageSize=limit, includeMovie="true") or {}
    records = page.get("records") or []
    return {"total": page.get("totalRecords", len(records)), "items": [queue_summary(q) for q in records]}


def register(mcp: MCPServer, svc: ArrService, default_availability: str) -> None:
    async def library_movie(tmdb_id: int) -> dict | None:
        found = await svc.get("/movie", tmdbId=tmdb_id)
        return found[0] if found else None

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
        results = await svc.get("/movie/lookup", term=query) or []
        log.info("search_movies %r -> %d results", query, len(results))
        return {"query": query, "results": [lookup_summary(m) for m in results[:limit]]}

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
        existing = await library_movie(tmdb_id)
        if existing:
            log.info("add_movie tmdb=%s -> already in library", tmdb_id)
            return {"result": "already_in_library", "movie": library_summary(existing)}

        wanted = (minimum_availability or default_availability).strip().lower()
        availability = {v.lower(): v for v in AVAILABILITY_VALUES}.get(wanted)
        if not availability:
            raise ToolError(f"minimum_availability must be one of: {', '.join(AVAILABILITY_VALUES)}")

        try:
            movie = await svc.get("/movie/lookup/tmdb", tmdbId=tmdb_id)
        except ToolError as e:
            if "HTTP 404" not in str(e):
                raise
            movie = None
        if not movie or not movie.get("title"):
            raise ToolError(f"TMDB id {tmdb_id} wasn't found. Use search_movies to get a valid id.")

        profile = await svc.quality_profile(quality_profile)
        folder = await svc.root_folder(root_folder)

        body = dict(movie)
        body.pop("id", None)
        body.update(
            {
                "qualityProfileId": profile["id"],
                "rootFolderPath": folder["path"],
                "monitored": monitored,
                "minimumAvailability": availability,
                "addOptions": {"searchForMovie": search_now, "monitor": "movieOnly"},
            }
        )
        added = await svc.post("/movie", body) or {}
        log.info("add_movie tmdb=%s -> added %r (%s)", tmdb_id, added.get("title"), added.get("year"))
        return {
            "result": "added",
            "searching_now": search_now,
            "quality_profile": profile.get("name"),
            "root_folder": folder.get("path"),
            "movie": library_summary(added),
        }

    @mcp.tool(annotations=READ_ONLY)
    async def get_movie_status(query: str) -> dict:
        """Check whether a movie is in the library and whether it has downloaded.

        query: a title (optionally with year) or a numeric TMDB id. Includes live download
        progress for anything currently in the queue (new grabs and upgrades).
        """
        query = query.strip()
        if not query:
            raise ToolError("query is empty")

        if query.isdigit():
            m = await library_movie(int(query))
            found = [m] if m else []
        else:
            candidates = await svc.get("/movie/lookup", term=query) or []
            owned = [c for c in candidates if c.get("id")][:5]
            if not owned:
                others = [lookup_summary(c) for c in candidates[:3]]
                return {"query": query, "in_library": False, "closest_matches_not_in_library": others}
            found = [m for c in owned if (m := await library_movie(c["tmdbId"]))]

        movies = []
        for m in found:
            summary = library_summary(m)
            queue = await svc.get("/queue/details", movieId=m["id"]) or []
            if queue:
                summary["in_queue"] = [queue_summary(q) for q in queue]
            movies.append(summary)
        return {"query": query, "in_library": bool(movies), "movies": movies}

    @mcp.tool(annotations=WRITE)
    async def search_for_movie(tmdb_id: int) -> dict:
        """Trigger a fresh indexer search for a movie that's already in the library
        (useful when it was added but nothing has downloaded)."""
        m = await library_movie(tmdb_id)
        if not m:
            raise ToolError("That movie isn't in the library yet. Use add_movie instead.")
        cmd = await svc.post("/command", {"name": "MoviesSearch", "movieIds": [m["id"]]}) or {}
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
        opts = await svc.options()
        opts["defaults"]["minimum_availability"] = default_availability
        return opts
