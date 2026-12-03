import asyncio, json, sys, urllib.request
from mcp.client.client import Client
URL = sys.argv[1]

async def call(c, name, args):
    r = await c.call_tool(name, args)
    txt = " ".join(x.text for x in r.content if hasattr(x, "text"))
    print(f"--- {name} {args} -> {'ERROR' if r.is_error else 'ok'}\n{txt[:700]}\n")
    return r

async def main():
    async with Client(URL) as c:
        await call(c, "add_movie", {"tmdb_id": 603, "quality_profile": "4k-nope"})
        await call(c, "add_movie", {"tmdb_id": 603, "minimum_availability": "soon"})
        await call(c, "add_movie", {"tmdb_id": 603})
        post = json.load(urllib.request.urlopen("http://127.0.0.1:7878/debug"))["last_post"]
        print("POST body sent to Radarr:", {k: post.get(k) for k in ("title","tmdbId","qualityProfileId","rootFolderPath","monitored","minimumAvailability","addOptions","id")}, "\n")
        await call(c, "add_movie", {"tmdb_id": 603})  # already in library
        await call(c, "add_movie", {"tmdb_id": 999999})
        await call(c, "get_movie_status", {"query": "matrix"})
        await call(c, "get_movie_status", {"query": "438631"})
        await call(c, "get_movie_status", {"query": "12345"})
        await call(c, "get_movie_status", {"query": "Reloaded"})
        await call(c, "get_download_queue", {})
        await call(c, "search_for_movie", {"tmdb_id": 603})
        await call(c, "search_for_movie", {"tmdb_id": 604})
        await call(c, "add_movie", {"tmdb_id": 604, "quality_profile": "ultra-hd", "root_folder": "/mnt/pool/kids-movies", "search_now": False, "minimum_availability": "incinemas"})
        post = json.load(urllib.request.urlopen("http://127.0.0.1:7878/debug"))["last_post"]
        print("POST body 2:", {k: post.get(k) for k in ("qualityProfileId","rootFolderPath","minimumAvailability","addOptions")})
asyncio.run(main())
