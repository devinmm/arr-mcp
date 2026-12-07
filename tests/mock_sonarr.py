"""Minimal fake Sonarr API v3 (Sonarr v4 shapes) for testing the MCP server."""
import copy
import itertools

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

API_KEY = "testkey"
_ids = itertools.count(200)


def _seasons(n, eps=10, have=None):
    out = [{"seasonNumber": 0, "monitored": False}]
    for i in range(1, n + 1):
        stats = None
        if have is not None:
            stats = {"episodeFileCount": have.get(i, 0), "episodeCount": eps, "totalEpisodeCount": eps,
                     "sizeOnDisk": have.get(i, 0) * 1_500_000_000, "percentOfEpisodes": 100.0 * have.get(i, 0) / eps}
        out.append({"seasonNumber": i, "monitored": True, **({"statistics": stats} if stats else {})})
    return out


CATALOG = {
    81189: {"tvdbId": 81189, "tmdbId": 1396, "imdbId": "tt0903747", "title": "Breaking Bad", "year": 2008,
            "status": "ended", "network": "AMC", "seasons": _seasons(5), "firstAired": "2008-01-20T00:00:00Z",
            "runtime": 47, "genres": ["Crime", "Drama"], "certification": "TV-MA",
            "ratings": {"votes": 100, "value": 9.3}, "overview": "A chemistry teacher...", "seriesType": "standard",
            "remotePoster": "https://artworks.thetvdb.com/bb.jpg"},
    273181: {"tvdbId": 273181, "title": "Better Call Saul", "year": 2015, "status": "ended", "network": "AMC",
             "seasons": _seasons(6), "seriesType": "standard", "overview": "Jimmy McGill..."},
    121361: {"tvdbId": 121361, "title": "Game of Thrones", "year": 2011, "status": "ended", "network": "HBO",
             "seasons": _seasons(8), "seriesType": "standard", "overview": "Seven noble families..."},
}
LIBRARY = {
    121361: {**CATALOG[121361], "id": 9, "monitored": True, "path": "/mnt/pool/tv/Game of Thrones",
             "seasons": _seasons(8, have={1: 10, 2: 10, 3: 4}), "added": "2025-03-01T00:00:00Z",
             "nextAiring": None, "previousAiring": "2019-05-20T01:00:00Z",
             "statistics": {"seasonCount": 8, "episodeFileCount": 24, "episodeCount": 80,
                            "totalEpisodeCount": 80, "sizeOnDisk": 36_000_000_000, "percentOfEpisodes": 30.0}},
}
LAST_POST = {}
COMMANDS = []
LANGUAGE_PROFILE_STATUS = {"code": 200}


def auth(handler):
    async def wrapped(request: Request):
        if request.headers.get("x-api-key") != API_KEY:
            return JSONResponse({"message": "Unauthorized"}, status_code=401)
        return await handler(request)
    return wrapped


def _with_lib(s):
    return copy.deepcopy(LIBRARY.get(s["tvdbId"], s))


@auth
async def lookup(request):
    term = request.query_params["term"].lower()
    if term.startswith("tvdb:"):
        tid = int(term[5:])
        hits = [CATALOG[tid]] if tid in CATALOG else []
    else:
        words = term.split()
        hits = [s for s in CATALOG.values() if all(w in s["title"].lower() for w in words)]
        if "bad" in term:  # lookup also returns related shows
            hits.append(CATALOG[273181])
    return JSONResponse([_with_lib(s) for s in hits])


@auth
async def series(request):
    if request.method == "POST":
        body = await request.json()
        LAST_POST.clear()
        LAST_POST.update(body)
        if body["tvdbId"] in LIBRARY:
            return JSONResponse([{"propertyName": "TvdbId", "errorMessage": "This series has already been added"}], 400)
        required = ("qualityProfileId", "rootFolderPath", "addOptions", "seriesType")
        if any(not body.get(k) for k in required):
            return JSONResponse([{"propertyName": "x", "errorMessage": "missing fields"}], 400)
        s = {**body, "id": next(_ids), "path": f"{body['rootFolderPath']}/{body['title']}",
             "added": "2026-12-07T18:30:00Z", "statistics": {"episodeFileCount": 0, "episodeCount": 0,
             "totalEpisodeCount": 62, "sizeOnDisk": 0, "percentOfEpisodes": 0.0},
             "nextAiring": None}
        LIBRARY[s["tvdbId"]] = s
        return JSONResponse(s, status_code=201)
    tid = request.query_params.get("tvdbId")
    if tid:
        return JSONResponse([LIBRARY[int(tid)]] if int(tid) in LIBRARY else [])
    return JSONResponse(list(LIBRARY.values()))


@auth
async def qualityprofile(request):
    return JSONResponse([{"id": 1, "name": "Any"}, {"id": 6, "name": "HD-1080p"}, {"id": 7, "name": "WEB-2160p"}])


@auth
async def rootfolder(request):
    return JSONResponse([{"id": 1, "path": "/mnt/pool/tv", "freeSpace": 347_000_000_000_000, "accessible": True}])


@auth
async def languageprofile(request):
    if LANGUAGE_PROFILE_STATUS["code"] != 200:
        return JSONResponse({"message": "gone"}, status_code=LANGUAGE_PROFILE_STATUS["code"])
    return JSONResponse([{"id": 1, "name": "Deprecated"}])


def _pack_records(series_id, tvdb_id, title, season, count):
    return [{"id": 1000 + i, "seriesId": series_id, "episodeId": 500 + i, "seasonNumber": season,
             "series": {"title": title, "tvdbId": tvdb_id},
             "episode": {"seasonNumber": season, "episodeNumber": i, "title": f"Episode {i}"},
             "downloadId": "PACK-S03", "title": f"{title}.S0{season}.1080p", "status": "downloading",
             "trackedDownloadState": "downloading", "trackedDownloadStatus": "ok",
             "size": 15_000_000_000, "sizeleft": 6_000_000_000, "timeleft": "1.02:07:02.6885897",
             "quality": {"quality": {"name": "WEBDL-1080p"}}, "downloadClient": "NZBGet"}
            for i in range(5, 5 + count)]


SINGLE = {"id": 2000, "seriesId": 9, "episodeId": 900, "seasonNumber": 4,
          "series": {"title": "Game of Thrones", "tvdbId": 121361},
          "episode": {"seasonNumber": 4, "episodeNumber": 2, "title": "The Lion and the Rose"},
          "downloadId": "SINGLE-1", "title": "GoT.S04E02", "status": "queued",
          "trackedDownloadState": "downloading", "trackedDownloadStatus": "warning", "size": 2_000_000_000,
          "sizeleft": 2_000_000_000, "timeleft": "00:00:30", "quality": {"quality": {"name": "HDTV-1080p"}},
          "downloadClient": "NZBGet", "statusMessages": [{"title": "x", "messages": ["No files found are eligible"]}]}


def _queue_records():
    return _pack_records(9, 121361, "Game of Thrones", 3, 6) + [SINGLE]


@auth
async def queue(request):
    recs = _queue_records()
    return JSONResponse({"page": 1, "pageSize": 20, "totalRecords": len(recs), "records": recs})


@auth
async def queue_details(request):
    sid = int(request.query_params["seriesId"])
    return JSONResponse([r for r in _queue_records() if r["seriesId"] == sid])


@auth
async def command(request):
    body = await request.json()
    COMMANDS.append(body)
    return JSONResponse({"id": len(COMMANDS), "name": body["name"], "status": "queued"}, status_code=201)


@auth
async def status(request):
    return JSONResponse({"version": "4.0.15.2941"})


async def debug(request):
    return JSONResponse({"last_post": LAST_POST, "commands": COMMANDS})


async def set_lang(request):
    LANGUAGE_PROFILE_STATUS["code"] = int(request.query_params["code"])
    return JSONResponse(LANGUAGE_PROFILE_STATUS)


app = Starlette(routes=[
    Route("/api/v3/series/lookup", lookup),
    Route("/api/v3/series", series, methods=["GET", "POST"]),
    Route("/api/v3/qualityprofile", qualityprofile),
    Route("/api/v3/rootfolder", rootfolder),
    Route("/api/v3/languageprofile", languageprofile),
    Route("/api/v3/queue", queue),
    Route("/api/v3/queue/details", queue_details),
    Route("/api/v3/command", command, methods=["POST"]),
    Route("/api/v3/system/status", status),
    Route("/debug", debug),
    Route("/set_lang", set_lang),
])

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8989, log_level="warning")
