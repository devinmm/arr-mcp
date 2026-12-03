# radarr-mcp

A small remote MCP server that lets Claude search for movies and add them to Radarr.
Runs as a container on `plex`, sits behind Traefik, and is added to Claude as a custom connector.

## Tools

| Tool | What it does |
|---|---|
| `search_movies` | Title search (or `tmdb:` / `imdb:` ids); shows whether each result is already in the library |
| `add_movie` | Adds by TMDB id with your default profile/root folder, and starts a search |
| `get_movie_status` | "Do I have X / has it downloaded yet?" with live queue progress |
| `get_download_queue` | What's downloading or stuck right now |
| `search_for_movie` | Re-runs the indexer search for a movie already in the library |
| `get_radarr_options` | Quality profiles, root folders with free space, and a connectivity check |

There are no delete or edit tools on purpose.

## Deploy

```bash
# 1. Put the folder on the server
scp -r radarr-mcp plex:/home/devin/docker/
ssh plex && cd ~/docker/radarr-mcp

# 2. Configure
cp .env.example .env
openssl rand -hex 24          # paste into MCP_SECRET_PATH
nano .env                     # add RADARR_API_KEY, pick defaults

# 3. Check the three Traefik names in docker-compose.yml match your stack:
#    network "traefik", entrypoint "websecure", certresolver "cloudflare"

# 4. DNS: point radarr-mcp.ddhtech.ca at the server (skip if you have a wildcard record)

# 5. Start it and test from inside the container
docker compose up -d --build
docker compose exec radarr-mcp python smoke_test.py "the matrix"
```

## Connect it to Claude

1. In Claude (web or desktop): **Customize → Connectors → Add custom connector**.
2. Name: `Radarr`. URL: `https://radarr-mcp.ddhtech.ca/<MCP_SECRET_PATH>/mcp`
3. Authentication: **No sign in**. Add.
4. In a chat, enable the connector and try "add Dune Part Two to my server".

Once added on the web, it's available on mobile too.

## Security model

Claude connects from Anthropic's cloud, not your network, so the server has to be public. It's locked down three ways:

- **IP allowlist:** Traefik only accepts `160.79.104.0/21`, Anthropic's published egress range.
- **Secret path:** Traefik only routes `/<MCP_SECRET_PATH>/…`; anything else is a 404. Treat the full URL like a password.
- **Limited blast radius:** the Radarr API key never leaves the container, and the tools can't delete or edit anything.

Uvicorn access logging is off so the secret path never ends up in logs.
If you later want real per-user sign-in, Claude supports OAuth (DCR) on custom connectors. That's the upgrade path.

## Troubleshooting

- **"Can't reach Radarr" from tools:** Radarr runs natively on the host. If `ufw` is on, allow the Docker bridge:
  `sudo ufw allow from 172.16.0.0/12 to any port 7878 proto tcp`. Or set `RADARR_URL=http://192.168.1.117:7878`.
- **Claude says it can't connect (403):** Traefik is seeing a different source IP. If the DNS record is proxied through Cloudflare (orange cloud), set it to DNS-only, or the allowlist sees Cloudflare's IPs. Same applies if you route this through the Pangolin VPS later.
- **401 from Radarr:** wrong `RADARR_API_KEY`.
- **Logs:** `docker compose logs -f radarr-mcp` shows each search and add.
