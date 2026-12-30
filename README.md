# arr-mcp

A small remote MCP server that lets Claude search for and add movies (Radarr) and TV shows (Sonarr).
Runs as a Docker container behind Traefik, and is added to Claude as a custom connector.

Each service is optional: set its API key to turn its tools on.

## Tools

**Movies (Radarr)**

| Tool | What it does |
|---|---|
| `search_movies` | Title search (or `tmdb:` / `imdb:` ids); shows whether each result is already in the library |
| `add_movie` | Adds by TMDB id with your default profile and root folder, and starts a search |
| `get_movie_status` | "Do I have X / has it downloaded yet?" with live queue progress (including upgrades) |
| `search_for_movie` | Re-runs the indexer search for a movie already in the library |
| `get_radarr_options` | Quality profiles, root folders with free space, and a connectivity check |

**TV (Sonarr)**

| Tool | What it does |
|---|---|
| `search_series` | Title search (or `tvdb:` ids) with network, status, seasons, and library flag |
| `add_series` | Adds by TVDB id; `monitor` picks what to grab (`all`, `future`, `firstSeason`, `latestSeason`, …) |
| `get_series_status` | Episodes downloaded per season, next and previous air dates, and what's downloading |
| `search_for_series` | Re-searches missing episodes for a whole series or one season |
| `get_sonarr_options` | Quality profiles, root folders, monitor options, and a connectivity check |

**Both**

| Tool | What it does |
|---|---|
| `get_download_queue` | What's downloading across Radarr and Sonarr; season packs show as one item |

There are no delete or edit tools on purpose.

## Upgrading from radarr-mcp

Your connector URL, secret, and existing `.env` keep working.

```bash
cd ~/docker/radarr-mcp
git checkout docker-compose.yml   # only if you edited it; Traefik names now live in .env
git pull
nano .env    # add SONARR_API_KEY, plus TRAEFIK_* if yours differ from the defaults
docker compose up -d --build --remove-orphans
docker compose exec arr-mcp python smoke_test.py "the matrix" "the bear"
```

`--remove-orphans` removes the old `radarr-mcp` container, since the service is now called `arr-mcp`.
Claude picks up the new tools automatically.

## Fresh install

```bash
git clone https://github.com/devinmm/arr-mcp ~/docker/arr-mcp && cd ~/docker/arr-mcp
cp .env.example .env
openssl rand -hex 24          # paste into MCP_SECRET_PATH
nano .env                     # API keys, hostname, Traefik names, defaults
docker compose up -d --build
docker compose exec arr-mcp python smoke_test.py
```

Point DNS for `PUBLIC_HOSTNAME` at the server (skip if you have a wildcard record).

## Connect it to Claude

1. In Claude (web or desktop): **Customize → Connectors → Add custom connector**.
2. URL: `https://<PUBLIC_HOSTNAME>/<MCP_SECRET_PATH>/mcp`
3. Authentication: **No sign in**. Add.

Once added on the web, it's available on mobile too.

## Security model

Claude connects from Anthropic's cloud, not your network, so the server has to be public. It's locked down three ways:

- **IP allowlist:** Traefik only accepts `160.79.104.0/21`, Anthropic's published egress range.
- **Secret path:** Traefik only routes `/<MCP_SECRET_PATH>/…`; anything else is a 404. Treat the full URL like a password.
- **Limited blast radius:** API keys never leave the container, and the tools can't delete or edit anything.

Uvicorn access logging is off so the secret path never ends up in logs.
If you later want real per-user sign-in, Claude supports OAuth (DCR) on custom connectors. That's the upgrade path.

## Development

```bash
pip install -r requirements.txt
python tests/mock_radarr.py & python tests/mock_sonarr.py &
RADARR_URL=http://127.0.0.1:7878 RADARR_API_KEY=testkey \
SONARR_URL=http://127.0.0.1:8989 SONARR_API_KEY=testkey \
MCP_SECRET_PATH=abcdef0123456789abcdef0123456789 python server.py &
python tests/e2e.py http://127.0.0.1:8000/abcdef0123456789abcdef0123456789/mcp
```

Layout: `arr_mcp/core.py` (shared client and formatting), `arr_mcp/radarr.py`, `arr_mcp/sonarr.py`, `arr_mcp/server.py` (config, combined queue, HTTP app).

## Troubleshooting

- **"Can't reach Radarr/Sonarr":** both run natively on the host. If `ufw` is on, allow the Docker bridge:
  `sudo ufw allow from 172.16.0.0/12 to any port 7878,8989 proto tcp`. Or use `http://<server LAN IP>:<port>`.
- **Claude can't connect (403):** Traefik is seeing a different source IP. If the DNS record is proxied through Cloudflare (orange cloud), set it to DNS-only. Same if you put another proxy or tunnel in front of Traefik.
- **401 from a service:** wrong API key for that service.
- **Logs:** `docker compose logs -f arr-mcp` shows each search and add.
