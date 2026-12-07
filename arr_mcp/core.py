"""Shared pieces for every *arr service: config, HTTP client, and formatting."""

from __future__ import annotations

import os
import re
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

GB = 1000**3  # decimal gigabytes, matching what the *arr UIs show

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)


def env(*names: str, default: str = "") -> str:
    """First non-empty environment variable among names (later names are legacy aliases)."""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return default


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #


def gb(n: int | float | None) -> float:
    return round((n or 0) / GB, 2)


def trim(text: str | None, n: int) -> str | None:
    if not text:
        return None
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def compact(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, [], "", {})}


def quality_name(obj: dict | None) -> str | None:
    return (((obj or {}).get("quality") or {}).get("quality") or {}).get("name")


def date_only(value: str | None) -> str | None:
    return value[:10] if value else None


def minutes(value: str | None) -> str | None:
    """'2026-12-08T02:00:00Z' -> '2026-12-08 02:00 UTC'."""
    if not value or len(value) < 16:
        return value or None
    return f"{value[:10]} {value[11:16]} UTC"


def time_left(value: str | None) -> str | None:
    """Turn .NET TimeSpan strings like '1.02:07:02.688' into '26h 7m'."""
    m = re.fullmatch(r"(?:(\d+)\.)?(\d+):(\d+):(\d+)(?:\.\d+)?", value or "")
    if not m:
        return value or None
    days, hours, mins, _ = (int(x or 0) for x in m.groups())
    hours += days * 24
    if hours:
        return f"{hours}h {mins}m"
    return f"{mins}m" if mins else "<1m"


def queue_base(q: dict) -> dict:
    """Fields common to Radarr and Sonarr queue records."""
    size = q.get("size") or 0
    left = q.get("sizeleft") or 0
    warnings = [
        msg for s in (q.get("statusMessages") or []) for msg in (s.get("messages") or []) if msg
    ]
    return {
        "status": q.get("status"),
        "state": q.get("trackedDownloadState"),
        "health": q.get("trackedDownloadStatus"),
        "progress_pct": round(100 * (size - left) / size, 1) if size else None,
        "size_gb": gb(size) if size else None,
        "time_left": time_left(q.get("timeleft")),
        "quality": quality_name(q),
        "download_client": q.get("downloadClient"),
        "warnings": warnings[:3],
        "error": q.get("errorMessage"),
    }


# --------------------------------------------------------------------------- #
# Service client
# --------------------------------------------------------------------------- #


class ArrService:
    """A Radarr or Sonarr instance reached over its v3 API."""

    def __init__(
        self,
        name: str,
        url: str,
        api_key: str,
        default_quality_profile: str = "",
        default_root_folder: str = "",
    ) -> None:
        self.name = name
        self.env_prefix = name.upper()
        self.url = url.strip().rstrip("/")
        self.api_key = api_key.strip()
        self.default_quality_profile = default_quality_profile.strip()
        self.default_root_folder = default_root_folder.strip().rstrip("/")
        self._client: httpx.AsyncClient | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=f"{self.url}/api/v3",
                headers={"X-Api-Key": self.api_key, "Accept": "application/json"},
                timeout=httpx.Timeout(30.0, connect=5.0),
            )
        return self._client

    async def request(self, method: str, path: str, *, params: dict | None = None, json: Any = None) -> Any:
        try:
            r = await self._http().request(method, path, params=params, json=json)
        except httpx.TimeoutException as e:
            raise ToolError(f"{self.name} took too long to respond. Try again in a moment.") from e
        except httpx.TransportError as e:
            raise ToolError(
                f"Can't reach {self.name} at {self.url} ({type(e).__name__}). "
                f"Check that {self.name} is running and reachable from the MCP container."
            ) from e
        if r.status_code == 401:
            raise ToolError(f"{self.name} rejected the API key (401). Check {self.env_prefix}_API_KEY.")
        if r.status_code >= 400:
            raise ToolError(f"{self.name} returned HTTP {r.status_code}: {_error_text(r)}")
        return r.json() if r.content else None

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params=params or None)

    async def post(self, path: str, body: Any) -> Any:
        return await self.request("POST", path, json=body)

    async def quality_profile(self, wanted: str | None) -> dict:
        profiles = await self.get("/qualityprofile") or []
        if not profiles:
            raise ToolError(f"{self.name} has no quality profiles configured.")
        wanted = (wanted or self.default_quality_profile or "").strip()
        if not wanted:
            return profiles[0]
        for p in profiles:
            if str(p.get("id")) == wanted or str(p.get("name", "")).lower() == wanted.lower():
                return p
        names = ", ".join(p.get("name", "?") for p in profiles)
        raise ToolError(f"No {self.name} quality profile called '{wanted}'. Available: {names}")

    async def root_folder(self, wanted: str | None) -> dict:
        folders = await self.get("/rootfolder") or []
        if not folders:
            raise ToolError(f"{self.name} has no root folders configured.")
        wanted = (wanted or self.default_root_folder or "").strip().rstrip("/")
        if not wanted:
            return folders[0]
        for f in folders:
            if str(f.get("path", "")).rstrip("/") == wanted or str(f.get("id")) == wanted:
                return f
        paths = ", ".join(f.get("path", "?") for f in folders)
        raise ToolError(f"No {self.name} root folder '{wanted}'. Available: {paths}")

    async def options(self) -> dict:
        status = await self.get("/system/status") or {}
        profiles = await self.get("/qualityprofile") or []
        folders = await self.get("/rootfolder") or []
        return {
            "version": status.get("version"),
            "quality_profiles": [{"id": p.get("id"), "name": p.get("name")} for p in profiles],
            "root_folders": [
                compact(
                    {
                        "path": f.get("path"),
                        "free_space_gb": gb(f.get("freeSpace")),
                        "accessible": f.get("accessible"),
                    }
                )
                for f in folders
            ],
            "defaults": {
                "quality_profile": self.default_quality_profile
                or (profiles[0].get("name") if profiles else None),
                "root_folder": self.default_root_folder or (folders[0].get("path") if folders else None),
            },
        }


def _error_text(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return r.text[:300] or r.reason_phrase
    if isinstance(body, list):  # validation errors
        msgs = [e.get("errorMessage") for e in body if isinstance(e, dict) and e.get("errorMessage")]
        if msgs:
            return "; ".join(msgs)
    if isinstance(body, dict):
        return str(body.get("message") or body.get("error") or body)[:300]
    return str(body)[:300]
