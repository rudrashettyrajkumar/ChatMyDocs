"""Report demo and suggested models that are no longer offered, soon withdrawn, or no
longer free.

A retired model breaks answers or uploads, and providers give short notice. OpenRouter's
lists are public. Groq's needs GROQ_API_KEY; without it, Groq models are not checked.

Run: python -m backend.scripts.check_models   (exit code 1 if action is needed)
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date, timedelta
from typing import Any

import httpx

from backend.utils.ai import BASE_URLS, CATALOG
from backend.utils.config import Settings, get_settings

_NOTICE = timedelta(days=45)


def problems(suggested: list[dict[str, str]], live: dict[str, Any], today: date) -> list[str]:
    found = []
    for model in suggested:
        name = model["id"]
        if name not in live:
            found.append(f"{name} is no longer offered")
        elif (ends := live[name].get("expiration_date")) and (
            date.fromisoformat(ends[:10]) <= today + _NOTICE
        ):
            found.append(f"{name} is withdrawn on {ends[:10]}")
        elif model["note"] == "free" and float(
            (live[name].get("pricing") or {}).get("prompt", 0)  # Groq's list has no prices
        ):
            found.append(f"{name} is no longer free")
    return found


def demo_models(settings: Settings, provider: str) -> list[dict[str, str]]:
    names = {
        settings.DEMO_REWRITER_MODEL,
        settings.DEMO_ANSWERER_MODEL,
        settings.DEMO_EMBED_MODEL,
        *settings.demo_fallbacks,
    }
    prefix = f"{provider}/"
    return [{"id": n.removeprefix(prefix), "note": "free"} for n in names if n.startswith(prefix)]


async def _live(provider: str, *paths: str, key: str | None = None) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with httpx.AsyncClient(timeout=20.0, headers=headers) as client:
        replies = await asyncio.gather(*(client.get(BASE_URLS[provider] + p) for p in paths))
    return {m["id"]: m for reply in replies for m in reply.raise_for_status().json()["data"]}


async def main() -> int:
    settings, today = get_settings(), date.today()
    live = await _live("openrouter", "/models", "/embeddings/models")
    suggested = CATALOG["chat"] + CATALOG["embed"] + demo_models(settings, "openrouter")
    found = problems(suggested, live, today)
    if settings.GROQ_API_KEY:
        live = await _live("groq", "/models", key=settings.GROQ_API_KEY)
        found += problems(demo_models(settings, "groq"), live, today)
    else:
        print("Groq models not checked: GROQ_API_KEY is not set.")
    print("\n".join(sorted(set(found))) if found else "Every checked model is available.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
