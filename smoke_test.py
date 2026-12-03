"""
Quick end-to-end check from inside the container:

    docker compose exec radarr-mcp python smoke_test.py "the matrix"

Connects to the local MCP endpoint, lists the tools, checks Radarr connectivity,
and runs one search. It never adds anything.
"""

import asyncio
import os
import sys

from mcp.client.client import Client


async def main(query: str) -> None:
    url = f"http://127.0.0.1:{os.environ.get('PORT', '8000')}/{os.environ['MCP_SECRET_PATH'].strip('/')}/mcp"
    async with Client(url) as client:
        tools = await client.list_tools()
        print("Tools:", ", ".join(t.name for t in tools.tools))
        for name, args in (("get_radarr_options", {}), ("search_movies", {"query": query, "limit": 3})):
            result = await client.call_tool(name, args)
            status = "ERROR" if result.is_error else "ok"
            text = " ".join(c.text for c in result.content if hasattr(c, "text"))
            print(f"\n{name} [{status}]\n{text[:2000]}")


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or "the matrix"))
