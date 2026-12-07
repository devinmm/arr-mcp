"""
Quick end-to-end check from inside the container:

    docker compose exec arr-mcp python smoke_test.py "the matrix" "the bear"

Connects to the local MCP endpoint, lists the tools, checks connectivity to each
enabled service, and runs one search per service. It never adds anything.
"""

import asyncio
import os
import sys

from mcp.client.client import Client


async def main(movie: str, show: str) -> None:
    secret = os.environ["MCP_SECRET_PATH"].strip("/")
    url = f"http://127.0.0.1:{os.environ.get('PORT', '8000')}/{secret}/mcp"
    async with Client(url) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        print("Tools:", ", ".join(sorted(names)))
        checks = [
            ("get_radarr_options", {}),
            ("search_movies", {"query": movie, "limit": 3}),
            ("get_sonarr_options", {}),
            ("search_series", {"query": show, "limit": 3}),
        ]
        for name, args in checks:
            if name not in names:
                continue
            result = await client.call_tool(name, args)
            text = " ".join(c.text for c in result.content if hasattr(c, "text"))
            print(f"\n{name} [{'ERROR' if result.is_error else 'ok'}]\n{text[:1500]}")


if __name__ == "__main__":
    args = sys.argv[1:]
    asyncio.run(main(args[0] if args else "the matrix", args[1] if len(args) > 1 else "the bear"))
