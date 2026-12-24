"""Answer agent — streamed, cited reply (ARCHITECTURE §3.2 step 5, §6; spec E4 Req 3).

Streams through the `answerer` role of `llm_router`, wrapped in
`guardrails.guard_stream()` so a leaked prompt-block marker cuts the stream
before it reaches the client (E1's output rail).

Unlike every other agent in this codebase, this module does NOT catch and
degrade its own failures: by the time a mid-stream error happens, tokens may
already have reached the client, so there is no "safe default" to substitute —
the failure must propagate to `chat_pipeline`, which turns it into the one SSE
`error` event (same "errors degrade, never break" contract, enforced one layer
up).
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

from backend.agents.retrieval_agent import RetrievedChunk
from backend.utils import llm_router, prompt_assembly
from backend.utils.ai import AI
from backend.utils.config import get_settings
from backend.utils.guardrails import guard_stream

# Matches citation markers the model emits inline, e.g. "...30 days [1][3]."
_CITATION_RE = re.compile(r"\[(\d+)\]")
# How models really write them: gpt-oss prefers 【1】 or 【1†L3-L5】, others [1, 2].
_CLOSED = re.compile(r"[\[【]([^\[\]【】]*)[\]】]")
_NUMBERS = re.compile(r"\s*(\d+(?:\s*[,;]\s*\d+)*)\s*(?:†.*)?", re.DOTALL)
_MAX_MARKER = 40
# The whole passage, so the reader can find the cited sentence in it. Only a chunk of
# unusual text is longer than this.
_PASSAGE_CHARS = 6000


async def plain_citations(tokens: AsyncIterator[str]) -> AsyncIterator[str]:
    """Rewrite every citation style to `[1]`. A marker can be spread over several tokens, so
    text is held back from an opening bracket until it closes or is too long for a marker."""

    def rewrite(match: re.Match[str]) -> str:
        numbers = _NUMBERS.fullmatch(match[1])
        if not numbers:
            return match[0]
        return "".join(f"[{n}]" for n in re.findall(r"\d+", numbers[1]))

    held = ""
    async for token in tokens:
        held = _CLOSED.sub(rewrite, held + token)
        # Only the last bracket can still be open; the ones before it were handled above.
        start = max(held.rfind("["), held.rfind("【"))
        is_open = start >= 0 and not re.search(r"[\]】]", held[start:])
        if not is_open or len(held) - start > _MAX_MARKER:
            start = len(held)
        if held[:start]:
            yield held[:start]
        held = held[start:]
    if held:
        yield held


def stream_answer(
    chunks: list[RetrievedChunk],
    history: list[dict[str, str]],
    question: str,
    low_relevance: bool,
    ai: AI,
) -> AsyncIterator[str]:
    """Guarded answer token stream for the assembled prompt (spec Req 2/3).

    Any router/provider failure or `GuardrailTripped` propagates to the caller.
    """
    messages = prompt_assembly.build_messages(chunks, history, question, low_relevance)
    limit = get_settings().MAX_ANSWER_TOKENS
    tokens = llm_router.stream("answerer", messages, ai, max_tokens=limit)
    return plain_citations(guard_stream(tokens))


def _pages(chunk: RetrievedChunk) -> str:
    """`"14"` or `"14-16"` for a chunk spanning pages — the `sources` event's
    `pages` field (spec Req 3), distinct from the prompt's `citation_label`."""
    if chunk.page_start == chunk.page_end:
        return str(chunk.page_start)
    return f"{chunk.page_start}-{chunk.page_end}"


def cited_sources(chunks: list[RetrievedChunk], answer_text: str) -> list[dict[str, object]]:
    """The `sources` SSE event payload (spec Req 3).

    `cited` is true only for chunks whose `[n]` actually appears in the final
    answer text — a citation number the model never used stays `cited: false`
    rather than being dropped, so the UI can still show it dimmed.
    """
    cited_numbers = {int(m) for m in _CITATION_RE.findall(answer_text)}
    return [
        {
            "n": chunk.n,
            "doc_id": chunk.doc_id,
            "filename": chunk.filename,
            "pages": _pages(chunk),
            "snippet": chunk.text[:_PASSAGE_CHARS],
            "score": chunk.score,
            "cited": chunk.n in cited_numbers,
        }
        for chunk in chunks
    ]
