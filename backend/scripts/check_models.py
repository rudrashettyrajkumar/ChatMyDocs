"""Report configured models that OpenRouter or Groq no longer offers, or has
announced it will withdraw.

A retired model breaks answers or uploads, and providers give short notice.
OpenRouter's lists are public. Groq's needs GROQ_API_KEY; without it, Groq models
are reported as not checked.

Run: python -m backend.scripts.check_models   (exit code 1 if action is needed)
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date, timedelta

import httpx

from backend.utils.config import Settings, get_settings

_OPENROUTER = "https://openrouter.ai/api/v1"
_GROQ = "https://api.groq.com/openai/v1"
_NOTICE = timedelta(days=45)
_FIELDS = ("REWRITER_MODEL", "ANSWERER_MODEL", "FALLBACK_MODEL", "EMBED_MODEL")

#: {provider: {model id: announced end date or None}}
Live = dict[str, dict[str, str | None]]


def problems(settings: Settings, live: Live, today: date) -> list[str]:
    found = []
    for field in _FIELDS:
        provider, _, model = getattr(settings, field).partition("/")
        if provider not in live:
            continue
        if model not in live[provider]:
            found.append(f"{field}: {provider}/{model} is no longer offered")
        elif (ends := live[provider][model]) and date.fromisoformat(ends[:10]) <= today + _NOTICE:
            found.append(f"{field}: {provider}/{model} is withdrawn on {ends[:10]}")
    return found


async def _fetch(client: httpx.AsyncClient, url: str, key: str | None = None):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    response = await client.get(url, headers=headers)
    response.raise_for_status()
    return {model["id"]: model.get("expiration_date") for model in response.json()["data"]}


async def live_models(groq_key: str | None) -> Live:
    async with httpx.AsyncClient(timeout=20.0) as client:
        chat, embeddings = await asyncio.gather(
            _fetch(client, f"{_OPENROUTER}/models"),
            _fetch(client, f"{_OPENROUTER}/embeddings/models"),
        )
        live: Live = {"openrouter": {**chat, **embeddings}}
        if groq_key:
            live["groq"] = await _fetch(client, f"{_GROQ}/models", groq_key)
    return live


async def main() -> int:
    settings = get_settings()
    live = await live_models(settings.GROQ_API_KEY)
    if "groq" not in live:
        print("Groq models not checked: GROQ_API_KEY is not set.")
    found = problems(settings, live, date.today())
    print("\n".join(found) if found else "Every checked model is available.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
