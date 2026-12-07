"""Sonarr (TV) tools."""

from __future__ import annotations

import logging

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .core import READ_ONLY, WRITE, ArrService, compact, date_only, gb, minutes, queue_base, trim

log = logging.getLogger("arr-mcp.sonarr")

MONITOR_VALUES = (
    "all", "future", "missing", "existing", "pilot",
    "firstSeason", "lastSeason", "latestSeason", "recent", "none",
)  # fmt: skip
SERIES_TYPES = ("standard", "daily", "anime")


def _pick(value: str | None, allowed: tuple[str, ...], field: str) -> str:
    match = {v.lower(): v for v in allowed}.get((value or "").strip().lower())
    if not match:
        raise ToolError(f"{field} must be one of: {', '.join(allowed)}")
    return match


def _real_seasons(s: dict) -> list[dict]:
    return [x for x in (s.get("seasons") or []) if (x.get("seasonNumber") or 0) > 0]


def lookup_summary(s: dict) -> dict:
    return compact(
        {
            "tvdb_id": s.get("tvdbId"),
            "tmdb_id": s.get("tmdbId") or None,
            "imdb_id": s.get("imdbId"),
            "title": s.get("title"),
            "year": s.get("year") or None,
            "status": s.get("status"),
            "network": s.get("network"),
            "seasons": len(_real_seasons(s)) or None,
            "first_aired": date_only(s.get("firstAired")),
            "runtime_min": s.get("runtime") or None,
            "genres": (s.get("genres") or [])[:4],
            "certification": s.get("certification"),
            "rating": ((s.get("ratings") or {}).get("value")) or None,
            "overview": trim(s.get("overview"), 300),
            "in_library": bool(s.get("id")),
            "poster_url": s.get("remotePoster"),
        }
    )


def library_summary(s: dict, include_seasons: bool = True) -> dict:
    st = s.get("statistics") or {}
    seasons = []
    if include_seasons:
        for x in _real_seasons(s):
            xs = x.get("statistics") or {}
            seasons.append(
                compact(
                    {
                        "season": x.get("seasonNumber"),
                        "monitored": x.get("monitored"),
                        "downloaded": xs.get("episodeFileCount"),
                        "wanted": xs.get("episodeCount"),
                        "total": xs.get("totalEpisodeCount"),
                    }
                )
            )
    return compact(
        {
            "sonarr_id": s.get("id"),
            "tvdb_id": s.get("tvdbId"),
            "title": s.get("title"),
            "year": s.get("year") or None,
            "status": s.get("status"),
            "network": s.get("network"),
            "monitored": s.get("monitored"),
            "series_type": s.get("seriesType"),
            "episodes_downloaded": st.get("episodeFileCount"),
            "episodes_wanted": st.get("episodeCount"),
            "episodes_total": st.get("totalEpisodeCount"),
            "percent_complete": round(st["percentOfEpisodes"], 1) if st.get("percentOfEpisodes") is not None else None,
            "size_on_disk_gb": gb(st.get("sizeOnDisk")) if st.get("sizeOnDisk") else None,
            "next_airing": minutes(s.get("nextAiring")),
            "previous_airing": minutes(s.get("previousAiring")),
            "added": date_only(s.get("added")),
            "path": s.get("path"),
            "seasons": seasons,
        }
    )


def _episode_label(ep: dict | None, q: dict) -> str | None:
    season = (ep or {}).get("seasonNumber", q.get("seasonNumber"))
    number = (ep or {}).get("episodeNumber")
    if season is None or number is None:
        return None
    return f"S{season:02d}E{number:02d}"


def group_queue(records: list[dict]) -> list[dict]:
    """Collapse season packs (one queue record per episode) into one item per download."""
    groups: dict[str, list[dict]] = {}
    for q in records:
        groups.setdefault(str(q.get("downloadId") or q.get("id")), []).append(q)

    items = []
    for recs in groups.values():
        first = recs[0]
        series = first.get("series") or {}
        labels = sorted(filter(None, (_episode_label(q.get("episode"), q) for q in recs)))
        if len(labels) > 4:
            episodes = f"{labels[0]}–{labels[-1]} ({len(labels)} episodes)"
        else:
            episodes = ", ".join(labels) or None
        title = (first.get("episode") or {}).get("title") if len(recs) == 1 else None
        items.append(
            compact(
                {
                    "series": series.get("title") or first.get("title"),
                    "tvdb_id": series.get("tvdbId"),
                    "episodes": episodes,
                    "episode_title": title,
                    **queue_base(first),
                }
            )
        )
    return items


async def fetch_queue(svc: ArrService, limit: int) -> dict:
    page = await svc.get(
        "/queue", page=1, pageSize=min(limit * 5, 250), includeSeries="true", includeEpisode="true"
    ) or {}
    items = group_queue(page.get("records") or [])
    return {"total": len(items), "items": items[:limit]}


def register(mcp: MCPServer, svc: ArrService, default_monitor: str) -> None:
    async def library_series(tvdb_id: int) -> dict | None:
        found = await svc.get("/series", tvdbId=tvdb_id)
        return found[0] if found else None

    @mcp.tool(annotations=READ_ONLY)
    async def search_series(query: str, limit: int = 8) -> dict:
        """Search for TV series by title (TVDB-backed lookup via Sonarr).

        Returns candidates with tvdb_id, year, network, status, season count, and whether
        each is already in the library. Accepts plain titles or "tvdb:81189" style ids.
        """
        query = query.strip()
        if not query:
            raise ToolError("query is empty")
        limit = max(1, min(limit, 20))
        results = await svc.get("/series/lookup", term=query) or []
        log.info("search_series %r -> %d results", query, len(results))
        return {"query": query, "results": [lookup_summary(s) for s in results[:limit]]}

    @mcp.tool(annotations=WRITE)
    async def add_series(
        tvdb_id: int,
        monitor: str | None = None,
        quality_profile: str | None = None,
        root_folder: str | None = None,
        series_type: str | None = None,
        search_now: bool = True,
        season_folder: bool = True,
    ) -> dict:
        """Add a TV series to Sonarr by its TVDB id (get it from search_series first).

        monitor: which episodes to grab — all, future, missing, existing, pilot, firstSeason,
          lastSeason, latestSeason, recent, or none (default from config). Use "future" when
          the user only wants new episodes, "firstSeason" to try a show out.
        series_type: standard, daily, or anime (default: what Sonarr detects).
        quality_profile / root_folder: names or paths from get_sonarr_options.
        search_now: search for the monitored missing episodes immediately (default true).
        If the series is already in the library, nothing is changed and its status is returned.
        """
        existing = await library_series(tvdb_id)
        if existing:
            log.info("add_series tvdb=%s -> already in library", tvdb_id)
            return {"result": "already_in_library", "series": library_summary(existing)}

        monitor_value = _pick(monitor or default_monitor, MONITOR_VALUES, "monitor")

        candidates = await svc.get("/series/lookup", term=f"tvdb:{tvdb_id}") or []
        series = next((s for s in candidates if s.get("tvdbId") == tvdb_id), None)
        if not series:
            raise ToolError(f"TVDB id {tvdb_id} wasn't found. Use search_series to get a valid id.")

        type_value = _pick(series_type or series.get("seriesType") or "standard", SERIES_TYPES, "series_type")
        profile = await svc.quality_profile(quality_profile)
        folder = await svc.root_folder(root_folder)

        body = dict(series)
        body.pop("id", None)
        body.update(
            {
                "qualityProfileId": profile["id"],
                "rootFolderPath": folder["path"],
                "monitored": monitor_value != "none",
                "seasonFolder": season_folder,
                "seriesType": type_value,
                "addOptions": {
                    "monitor": monitor_value,
                    "searchForMissingEpisodes": search_now,
                    "searchForCutoffUnmetEpisodes": False,
                },
            }
        )
        # Sonarr v3 requires a language profile; v4 ignores it.
        try:
            languages = await svc.get("/languageprofile") or []
            if languages:
                body["languageProfileId"] = languages[0]["id"]
        except ToolError:
            pass

        added = await svc.post("/series", body) or {}
        log.info("add_series tvdb=%s -> added %r (%s)", tvdb_id, added.get("title"), added.get("year"))
        return {
            "result": "added",
            "monitor": monitor_value,
            "searching_now": search_now and monitor_value != "none",
            "quality_profile": profile.get("name"),
            "root_folder": folder.get("path"),
            "series": library_summary(added, include_seasons=False),
        }

    @mcp.tool(annotations=READ_ONLY)
    async def get_series_status(query: str) -> dict:
        """Check whether a TV series is in the library: episodes downloaded per season,
        next and previous air dates, and anything currently downloading.

        query: a title or a numeric TVDB id.
        """
        query = query.strip()
        if not query:
            raise ToolError("query is empty")

        if query.isdigit():
            s = await library_series(int(query))
            found = [s] if s else []
        else:
            candidates = await svc.get("/series/lookup", term=query) or []
            owned = [c for c in candidates if c.get("id")][:5]
            if not owned:
                others = [lookup_summary(c) for c in candidates[:3]]
                return {"query": query, "in_library": False, "closest_matches_not_in_library": others}
            found = [s for c in owned if (s := await library_series(c["tvdbId"]))]

        shows = []
        for s in found:
            summary = library_summary(s)
            queue = await svc.get("/queue/details", seriesId=s["id"], includeEpisode="true") or []
            if queue:
                summary["in_queue"] = group_queue(queue)
            shows.append(summary)
        return {"query": query, "in_library": bool(shows), "series": shows}

    @mcp.tool(annotations=WRITE)
    async def search_for_series(tvdb_id: int, season_number: int | None = None) -> dict:
        """Trigger a fresh indexer search for missing episodes of a series already in the
        library — the whole series, or one season if season_number is given."""
        s = await library_series(tvdb_id)
        if not s:
            raise ToolError("That series isn't in the library yet. Use add_series instead.")
        if season_number is None:
            body = {"name": "SeriesSearch", "seriesId": s["id"]}
        else:
            if season_number not in {x.get("seasonNumber") for x in (s.get("seasons") or [])}:
                raise ToolError(f"{s.get('title')} has no season {season_number}.")
            body = {"name": "SeasonSearch", "seriesId": s["id"], "seasonNumber": season_number}
        cmd = await svc.post("/command", body) or {}
        log.info("search_for_series tvdb=%s season=%s -> command %s", tvdb_id, season_number, cmd.get("id"))
        return compact(
            {
                "result": "search_started",
                "title": s.get("title"),
                "season": season_number,
                "command_status": cmd.get("status"),
            }
        )

    @mcp.tool(annotations=READ_ONLY)
    async def get_sonarr_options() -> dict:
        """Show Sonarr's quality profiles and root folders (with free space), the server's
        defaults, and the Sonarr version. Also a quick connectivity check."""
        opts = await svc.options()
        opts["defaults"]["monitor"] = default_monitor
        opts["monitor_options"] = list(MONITOR_VALUES)
        return opts
