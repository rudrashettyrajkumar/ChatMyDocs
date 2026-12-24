"""Whose key pays for a request, and which models it may use.

* **Demo**, the default: the server's own Groq and OpenRouter keys, with free models only.
  `Target.check` refuses to send anything else with a server key, whatever the settings
  say, so the demo cannot cost money. Daily caps are in `middleware/rate_limit.py`.
* **Own key**: the visitor's OpenRouter key and models, sent as headers with each upload
  and question. It is never stored: not in Redis, not in the vector store, not in logs or
  error messages. It lives in an `AI` for as long as the request runs, and nothing falls
  back from it to a server key.

What went wrong at a provider is reported by status code only. Its error text is dropped,
because providers sometimes repeat part of the key in it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import Request

from backend.utils.config import get_settings

BASE_URLS = {
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
}
#: Chat models in Groq's free plan (console.groq.com/docs/rate-limits, 2026-12-25).
#: Groq bills nothing while the account is on that plan.
GROQ_FREE = frozenset({"openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"})

#: What the website suggests for an own key; `frontend` reads the same file.
CATALOG: dict[str, list[dict[str, str]]] = json.loads(
    (Path(__file__).resolve().parents[1] / "models.json").read_text(encoding="utf-8")
)
EMBED_MODELS = tuple(model["id"] for model in CATALOG["embed"])

_KEY = re.compile(r"sk-or-[A-Za-z0-9_-]{8,250}")
_MODEL = re.compile(r"[A-Za-z0-9~][\w.~-]{0,60}/[\w.:-]{1,100}", re.ASCII)


class AIError(RuntimeError):
    """An AI call failed. The message is written for the visitor and holds no
    provider text, so it is safe to show and to log."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


#: Repeating the call cannot help: the visitor has to change something first.
NEEDS_VISITOR = frozenset(
    {"invalid_key", "no_credit", "model_unavailable", "demo_limit", "demo_off", "own_key_needed"}
)


def is_free(provider: str, model: str) -> bool:
    if provider == "groq":
        return model in GROQ_FREE
    return provider == "openrouter" and model.endswith(":free")


@dataclass(frozen=True)
class Target:
    """One model at one provider, with the key that pays for it."""

    provider: str
    model: str
    key: str = field(repr=False)

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}

    @property
    def options(self) -> dict[str, object]:
        if not self.model.startswith("openai/gpt-oss"):
            return {}
        # These always reason before answering; "low" keeps the first word quick.
        if self.provider == "groq":
            return {"reasoning_effort": "low"}
        return {"reasoning": {"effort": "low"}}

    def check(self) -> None:
        """Called right before every request: a server key pays for free models only."""
        settings = get_settings()
        if self.key in (settings.GROQ_API_KEY, settings.OPENROUTER_API_KEY) and not is_free(
            self.provider, self.model
        ):
            raise AIError("demo_off", f"{self.model} is not a free model.")


@dataclass(frozen=True)
class AI:
    """What one request may use. Chat targets are tried in order."""

    demo: bool
    rewriter: tuple[Target, ...]
    answerer: tuple[Target, ...]
    embed_model: str  # for new uploads
    embed_key: str = field(repr=False)

    def chat(self, role: str) -> tuple[Target, ...]:
        return self.rewriter if role == "rewriter" else self.answerer

    def embedder(self, model: str) -> Target:
        if self.demo and not is_free("openrouter", model):
            raise AIError(
                "own_key_needed",
                f"A document here was prepared with {model}, which needs your own key. Add "
                "your key, or delete that document and upload it again.",
            )
        return Target("openrouter", model, self.embed_key)

    def error(self, status: int | None, model: str) -> AIError:
        """The visitor's message for a provider status (None: no usable answer)."""
        if self.demo:
            return AIError(
                "demo_busy",
                "The free AI models are busy right now. Wait a minute and try again, use your "
                "own OpenRouter key, or look at the prepared sample.",
            )
        if status == 401:
            return AIError(
                "invalid_key",
                "OpenRouter did not accept your API key. Check it, or create a new one at "
                "openrouter.ai/keys.",
            )
        if status in (402, 403):
            return AIError(
                "no_credit",
                f"Your OpenRouter key cannot pay for {model}: its credit or limit is used up. "
                "Add credit at openrouter.ai, or choose a free model.",
            )
        if status in (400, 404):
            return AIError(
                "model_unavailable",
                f"OpenRouter cannot run {model} for your key. Choose another model. Free "
                "models may also need to be allowed at openrouter.ai/settings/privacy.",
            )
        if status == 429:
            return AIError(
                "rate_limited",
                f"{model} is at its limit right now. Free models allow only a few requests a "
                "minute and a day. Wait a minute, or choose a paid model.",
            )
        return AIError(
            "provider_down", f"{model} did not answer. Try again, or choose another model."
        )


def own_ai(key: str, chat_model: str, embed_model: str) -> AI:
    chat = (Target("openrouter", chat_model, key),)
    return AI(demo=False, rewriter=chat, answerer=chat, embed_model=embed_model, embed_key=key)


def demo_ai() -> AI:
    settings = get_settings()
    keys = {"groq": settings.GROQ_API_KEY, "openrouter": settings.OPENROUTER_API_KEY}

    def chain(first: str) -> tuple[Target, ...]:
        names = dict.fromkeys([first, *settings.demo_fallbacks])
        split = [name.split("/", 1) for name in names]
        return tuple(Target(p, model, keys[p]) for p, model in split if keys.get(p))

    rewriter, answerer = chain(settings.DEMO_REWRITER_MODEL), chain(settings.DEMO_ANSWERER_MODEL)
    if not answerer or not keys["openrouter"]:
        raise AIError(
            "demo_off",
            "The free demo is switched off. Add your own OpenRouter key, or look at the "
            "prepared sample.",
        )
    return AI(
        demo=True,
        rewriter=rewriter,
        answerer=answerer,
        embed_model=settings.DEMO_EMBED_MODEL.removeprefix("openrouter/"),
        embed_key=keys["openrouter"],
    )


def request_ai(request: Request) -> AI:
    """FastAPI dependency. `main.py` turns an `AIError` raised here into a 400, not a 401:
    that would sign the visitor out of the website."""
    key = request.headers.get("x-ai-key", "").strip()
    if not key:
        return demo_ai()
    if not _KEY.fullmatch(key):
        raise AIError(
            "invalid_key", "This is not an OpenRouter API key. OpenRouter keys start with sk-or-."
        )
    chat = request.headers.get("x-ai-model", "").strip() or CATALOG["chat"][0]["id"]
    embed = request.headers.get("x-ai-embed-model", "").strip() or EMBED_MODELS[0]
    if not _MODEL.fullmatch(chat):
        raise AIError("invalid_model", "This is not a valid OpenRouter model name.")
    if embed not in EMBED_MODELS:
        # The table holds vectors of one size, which only these models are known to return.
        raise AIError("invalid_model", "This model cannot be used to search documents.")
    return own_ai(key, chat, embed)
