"""Minimal fake Radarr API v3 for testing the MCP server."""
import copy
import itertools

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

API_KEY = "testkey"
_ids = itertools.count(100)

CATALOG = {
    603: {"tmdbId": 603, "imdbId": "tt0133093", "title": "The Matrix", "year": 1999, "status": "released",
          "runtime": 136, "genres": ["Action", "Science Fiction"], "certification": "R", "studio": "Warner Bros.",
          "ratings": {"tmdb": {"value": 8.2}, "imdb": {"value": 8.7}}, "overview": "Set in the 22nd century " * 30,
          "remotePoster": "https://image.tmdb.org/t/p/original/matrix.jpg", "images": []},
    604: {"tmdbId": 604, "imdbId": "tt0234215", "title": "The Matrix Reloaded", "year": 2003, "status": "released",
          "runtime": 138, "genres": ["Action"], "ratings": {"tmdb": {"value": 7.0}}, "overview": "Neo returns.",
          "images": []},
    438631: {"tmdbId": 438631, "imdbId": "tt1160419", "title": "Dune", "year": 2021, "status": "released",
             "runtime": 155, "genres": ["Science Fiction"], "ratings": {"tmdb": {"value": 7.8}},
             "overview": "Paul Atreides...", "images": []},
}
LIBRARY: dict[int, dict] = {
    438631: {**CATALOG[438631], "id": 7, "monitored": True, "hasFile": True, "sizeOnDisk": 12_400_000_000,
             "movieFile": {"quality": {"quality": {"name": "Bluray-1080p"}}}, "minimumAvailability": "released",
             "isAvailable": True, "added": "2026-10-01T12:00:00Z", "path": "/mnt/pool/movies/Dune (2021)"},
}
COMMANDS = []
LAST_POST = {}


def auth(handler):
    async def wrapped(request: Request):
        if request.headers.get("x-api-key") != API_KEY:
            return JSONResponse({"message": "Unauthorized"}, status_code=401)
        return await handler(request)
    return wrapped


def _with_lib(m):
    lib = LIBRARY.get(m["tmdbId"])
    return copy.deepcopy(lib) if lib else copy.deepcopy(m)


@auth
async def lookup(request):
    term = request.query_params["term"].lower()
    if term.startswith("tmdb:"):
        hits = [CATALOG[int(term[5:])]] if int(term[5:]) in CATALOG else []
    else:
        hits = [m for m in CATALOG.values() if term.split(" 19")[0].split(" 20")[0] in m["title"].lower()]
    return JSONResponse([_with_lib(m) for m in hits])


@auth
async def lookup_tmdb(request):
    tid = int(request.query_params["tmdbId"])
    if tid not in CATALOG:
        return JSONResponse({"message": "NotFound"}, status_code=404)
    return JSONResponse(_with_lib(CATALOG[tid]))


@auth
async def movie(request):
    if request.method == "POST":
        body = await request.json()
        LAST_POST.clear()
        LAST_POST.update(body)
        if body["tmdbId"] in LIBRARY:
            return JSONResponse([{"propertyName": "TmdbId", "errorMessage": "This movie has already been added"}], 400)
        if not body.get("qualityProfileId") or not body.get("rootFolderPath"):
            return JSONResponse([{"propertyName": "x", "errorMessage": "missing fields"}], 400)
        m = {**body, "id": next(_ids), "hasFile": False, "sizeOnDisk": 0, "isAvailable": True,
             "added": "2026-12-03T04:00:00Z", "path": f"{body['rootFolderPath']}/{body['title']} ({body['year']})"}
        LIBRARY[m["tmdbId"]] = m
        return JSONResponse(m, status_code=201)
    tid = request.query_params.get("tmdbId")
    if tid:
        return JSONResponse([LIBRARY[int(tid)]] if int(tid) in LIBRARY else [])
    return JSONResponse(list(LIBRARY.values()))


@auth
async def qualityprofile(request):
    return JSONResponse([{"id": 1, "name": "Any"}, {"id": 4, "name": "HD-1080p"}, {"id": 5, "name": "Ultra-HD"}])


@auth
async def rootfolder(request):
    return JSONResponse([{"id": 1, "path": "/mnt/pool/movies", "freeSpace": 41_300_000_000_000, "accessible": True},
                         {"id": 2, "path": "/mnt/pool/kids-movies/", "freeSpace": 41_300_000_000_000, "accessible": True}])


QUEUE_ITEM = {"movieId": None, "title": "The.Matrix.1999.1080p", "status": "downloading",
              "trackedDownloadState": "downloading", "trackedDownloadStatus": "warning",
              "size": 10_000_000_000, "sizeleft": 2_500_000_000, "timeleft": "00:12:31",
              "quality": {"quality": {"name": "Bluray-1080p"}}, "downloadClient": "NZBGet",
              "statusMessages": [{"title": "x", "messages": ["Slow download"]}]}


@auth
async def queue(request):
    recs = []
    for m in LIBRARY.values():
        if not m.get("hasFile"):
            recs.append({**QUEUE_ITEM, "movieId": m["id"], "movie": {"title": m["title"], "year": m["year"], "tmdbId": m["tmdbId"]}})
    return JSONResponse({"page": 1, "pageSize": 20, "totalRecords": len(recs), "records": recs})


@auth
async def queue_details(request):
    mid = int(request.query_params["movieId"])
    return JSONResponse([{**QUEUE_ITEM, "movieId": mid} for m in LIBRARY.values() if m["id"] == mid and not m.get("hasFile")])


@auth
async def command(request):
    body = await request.json()
    COMMANDS.append(body)
    return JSONResponse({"id": len(COMMANDS), "name": body["name"], "status": "queued"}, status_code=201)


@auth
async def status(request):
    return JSONResponse({"version": "6.0.4.10291"})


async def debug(request):
    return JSONResponse({"last_post": LAST_POST, "commands": COMMANDS})


app = Starlette(routes=[
    Route("/api/v3/movie/lookup", lookup),
    Route("/api/v3/movie/lookup/tmdb", lookup_tmdb),
    Route("/api/v3/movie", movie, methods=["GET", "POST"]),
    Route("/api/v3/qualityprofile", qualityprofile),
    Route("/api/v3/rootfolder", rootfolder),
    Route("/api/v3/queue", queue),
    Route("/api/v3/queue/details", queue_details),
    Route("/api/v3/command", command, methods=["POST"]),
    Route("/api/v3/system/status", status),
    Route("/debug", debug),
])

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=7878, log_level="warning")
