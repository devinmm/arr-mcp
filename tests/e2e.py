"""
End-to-end test against tests/mock_radarr.py (port 7878) and tests/mock_sonarr.py (port 8989).

    python tests/e2e.py http://127.0.0.1:8000/<secret>/mcp [radarr] [sonarr]
"""
import asyncio
import json
import sys
import urllib.request

from mcp.client.client import Client

URL = sys.argv[1]
SERVICES = set(sys.argv[2:]) or {"radarr", "sonarr"}
failures = []


def debug(port, path="debug"):
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/{path}"))


async def call(c, name, args=None, expect_error=False):
    r = await c.call_tool(name, args or {})
    text = " ".join(x.text for x in r.content if hasattr(x, "text"))
    ok = r.is_error == expect_error
    print(f"{'PASS' if ok else 'FAIL'} {name} {args or ''} -> {'error' if r.is_error else 'ok'}: {text[:160]!r}")
    if not ok:
        failures.append((name, args, text))
    return text if r.is_error else json.loads(text)


def check(label, cond):
    print(f"{'PASS' if cond else 'FAIL'}   {label}")
    if not cond:
        failures.append((label, None, None))


async def radarr_tests(c):
    print("\n== Radarr")
    await call(c, "add_movie", {"tmdb_id": 603, "quality_profile": "4k-nope"}, expect_error=True)
    await call(c, "add_movie", {"tmdb_id": 603, "minimum_availability": "soon"}, expect_error=True)
    added = await call(c, "add_movie", {"tmdb_id": 603})
    check("movie added with default profile", added["result"] == "added" and added["quality_profile"] == "HD-1080p")
    post = debug(7878)["last_post"]
    check("radarr POST body", post["qualityProfileId"] == 4 and post["addOptions"] == {"searchForMovie": True, "monitor": "movieOnly"} and "id" not in post)
    again = await call(c, "add_movie", {"tmdb_id": 603})
    check("re-add is a no-op", again["result"] == "already_in_library")
    await call(c, "add_movie", {"tmdb_id": 999999}, expect_error=True)
    status = await call(c, "get_movie_status", {"query": "matrix"})
    check("movie status shows queue with clean time_left", status["movies"][0]["in_queue"][0]["time_left"] == "12m")
    await call(c, "search_for_movie", {"tmdb_id": 603})
    await call(c, "search_for_movie", {"tmdb_id": 604}, expect_error=True)
    opts = await call(c, "get_radarr_options")
    check("radarr options", opts["defaults"]["minimum_availability"] == "released" and opts["version"])


async def sonarr_tests(c):
    print("\n== Sonarr")
    found = await call(c, "search_series", {"query": "breaking bad"})
    check("series search", found["results"][0]["tvdb_id"] == 81189 and found["results"][0]["seasons"] == 5
          and not found["results"][0]["in_library"])
    got = await call(c, "get_series_status", {"query": "game of thrones"})
    show = got["series"][0]
    check("series stats", show["episodes_downloaded"] == 24 and show["seasons"][2]["downloaded"] == 4 and len(show["seasons"]) == 8)
    q = show["in_queue"]
    check("season pack grouped", len(q) == 2 and q[0]["episodes"] == "S03E05–S03E10 (6 episodes)" and q[0]["time_left"] == "26h 7m")
    check("single episode item", q[1]["episodes"] == "S04E02" and q[1]["episode_title"] == "The Lion and the Rose"
          and q[1]["warnings"] == ["No files found are eligible"])
    by_id = await call(c, "get_series_status", {"query": "121361"})
    check("status by tvdb id", by_id["in_library"])
    missing = await call(c, "get_series_status", {"query": "better call saul"})
    check("not-in-library status", missing["in_library"] is False and missing["closest_matches_not_in_library"])

    await call(c, "add_series", {"tvdb_id": 81189, "monitor": "everything"}, expect_error=True)
    await call(c, "add_series", {"tvdb_id": 81189, "series_type": "cartoon"}, expect_error=True)
    await call(c, "add_series", {"tvdb_id": 81189, "quality_profile": "nope"}, expect_error=True)
    added = await call(c, "add_series", {"tvdb_id": 81189, "monitor": "FUTURE", "quality_profile": "hd-1080p"})
    post = debug(8989)["last_post"]
    check("series added", added["result"] == "added" and added["monitor"] == "future")
    check("sonarr POST body", post["addOptions"] == {"monitor": "future", "searchForMissingEpisodes": True,
          "searchForCutoffUnmetEpisodes": False} and post["monitored"] is True and post["seasonFolder"] is True
          and post["seriesType"] == "standard" and post["qualityProfileId"] == 6 and post["languageProfileId"] == 1
          and post["rootFolderPath"] == "/mnt/pool/tv" and "id" not in post)
    again = await call(c, "add_series", {"tvdb_id": 81189})
    check("re-add is a no-op", again["result"] == "already_in_library")
    await call(c, "add_series", {"tvdb_id": 99999}, expect_error=True)

    debug(8989, "set_lang?code=404")
    added2 = await call(c, "add_series", {"tvdb_id": 273181, "monitor": "none", "search_now": True})
    post = debug(8989)["last_post"]
    check("monitor none -> unmonitored, no search", post["monitored"] is False and added2["searching_now"] is False)
    check("works without language profiles", "languageProfileId" not in post)

    await call(c, "search_for_series", {"tvdb_id": 121361, "season_number": 3})
    await call(c, "search_for_series", {"tvdb_id": 121361})
    cmds = debug(8989)["commands"]
    check("search commands", cmds[-2] == {"name": "SeasonSearch", "seriesId": 9, "seasonNumber": 3}
          and cmds[-1] == {"name": "SeriesSearch", "seriesId": 9})
    await call(c, "search_for_series", {"tvdb_id": 121361, "season_number": 12}, expect_error=True)
    await call(c, "search_for_series", {"tvdb_id": 5555}, expect_error=True)
    opts = await call(c, "get_sonarr_options")
    check("sonarr options", opts["defaults"]["monitor"] == "all" and "future" in opts["monitor_options"])


async def main():
    async with Client(URL) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        radarr_tools = {"search_movies", "add_movie", "get_movie_status", "search_for_movie", "get_radarr_options"}
        sonarr_tools = {"search_series", "add_series", "get_series_status", "search_for_series", "get_sonarr_options"}
        expected = {"get_download_queue"} | (radarr_tools if "radarr" in SERVICES else set()) | (
            sonarr_tools if "sonarr" in SERVICES else set())
        check(f"tool list matches {sorted(SERVICES)}: {sorted(names)}", names == expected)

        if "radarr" in SERVICES:
            await radarr_tests(c)
        if "sonarr" in SERVICES:
            await sonarr_tests(c)

        print("\n== Queue")
        q = await call(c, "get_download_queue")
        check("queue has each enabled service", set(q) == SERVICES)
        if "sonarr" in SERVICES:
            check("sonarr queue grouped", q["sonarr"]["total"] == 2)
        if SERVICES == {"radarr", "sonarr"}:
            only = await call(c, "get_download_queue", {"service": "sonarr"})
            check("service filter", set(only) == {"sonarr"})
        else:
            missing = ({"radarr", "sonarr"} - SERVICES).pop()
            await call(c, "get_download_queue", {"service": missing}, expect_error=True)

    print(f"\n{'ALL PASSED' if not failures else f'{len(failures)} FAILURE(S)'}")
    sys.exit(1 if failures else 0)


asyncio.run(main())
