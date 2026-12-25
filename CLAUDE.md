# DocChat — Project Memory

Portfolio Project #1: "Chat with your documents" — PDF upload → vector search → streamed,
page-cited answers. A generalized, demo-grade version of the MyShiva RAG pipeline.
Goal: live demo + Loom video that wins freelance clients. Built in ~1 week.

## Source of truth (read before implementing anything)
- `docs/ARCHITECTURE.md` — final design. NEVER contradict it; if a task seems to require
  deviating, STOP and ask the developer first.
- `docs/specs/` — one spec per epic. Implement exactly one epic per session.
- `docs/BUILD-PROMPTS.md` — the session prompt for each epic.
- MyShiva reference code (patterns to port, not import):
  `/mnt/d/PortfolioProjects/MyShiva/backend/`

## Hard constraints
- Free plans only: Render (512 MB, 0.1 CPU), Neon, Upstash, Cloudflare Pages, and free AI
  models. Never add a paid service without flagging it.
- **No LangChain/LangGraph/agent frameworks, no LiteLLM.** Plain Python asyncio + FastAPI,
  and direct HTTP calls to the providers (`utils/llm_router.py` says why).
- The server's own AI keys pay for free models only; `Target.check` in `utils/ai.py`
  enforces it. A visitor's own key is never stored, logged or put in an error message.
- The container is stateless: PDFs are parsed in memory, only vectors + Redis metadata
  persist. The one local model is the small embedding model that the image ships.

## Stack (locked)
FastAPI on Render, Singapore (`docchat-api`, https://docchat-api-d90p.onrender.com) ·
Postgres with pgvector on Neon (`docchat_chunks`; `VECTOR_STORE=qdrant` still works) ·
Upstash Redis (`dc:` prefix) · demo answers from Groq, then OpenRouter ·
bge-small-en-v1.5 embeddings on the server's CPU, 384 dimensions · PyMuPDF ·
React 18 + Vite + Tailwind + react-router on Cloudflare Pages.

## Auth & tenancy (added post-E-design, overrides original "no auth")
Self-contained **email/password auth**, no external provider: users live in Upstash
(`dc:user:{email}` + `dc:userid:{id}`, bcrypt-free PBKDF2 hashing via stdlib), and we
mint our OWN HS256 JWT (`JWT_SECRET`, 7-day). Login is required for everything. The
authenticated **user id is the tenant key** — it is what threads through the code as
`session_id` and scopes every vector search + `dc:*` key. Documents and chat history
**persist with the account** (no TTL); only the per-day rate-limit counters expire.
- Guests (`guest-<uuid>@demo.local`) are the exception: signed out after 24 h, then deleted with all their data (`backend/services/guests.py`). Registered accounts never expire.
Frontend: `/` landing, `/login`, `/register`, protected `/app`; JWT in localStorage,
sent as `Authorization: Bearer`; a 401 logs the user out. Light-first colorful
glassmorphism UI with a dark-mode toggle (see `docs/DESIGN-SYSTEM.md`).

## Non-negotiable invariants
1. **Input guardrail runs before any LLM call**; blocked messages never reach a model
   and are never stored in history. Tests assert zero router calls on that path.
2. **Every vector search carries the tenant (`session_id`) filter**, applied at one choke
   point. The tenant value is now the authenticated user id; the
   payload field name stays `session_id`. A test asserts cross-tenant isolation.
3. All model IDs, keys, and limits from env via `backend/utils/config.py` — never
   hardcoded.
4. Grounded answers only: cite [n] per claim; on low relevance say the documents don't
   cover it. Never invent document content.
5. Errors degrade, never break: timeout + fallback on every external call; the user
   always gets a valid SSE event, never a hang or raw traceback.
6. Prompt text lives in `backend/prompts/*.md`, never in Python strings.

## Code conventions
- Python 3.12, full type hints, async-first. `ruff` clean before any commit.
- Tests in `backend/tests/` mirroring module paths; external services mocked via
  `tests/conftest.py` fixtures — tests never hit real APIs (except the eval harness and
  smoke script, which are explicitly live and live in `scripts/`).
- Secrets: `.env` (gitignored) + `.env.example` (committed, blank values).

## Workflow
- One epic per session. After implementing: run pytest + ruff, then `/spec-check
  <spec path>` before declaring done.
- Commit format: `feat(E3): retrieval agent with RRF and session isolation`.
- If a spec is ambiguous: smallest reasonable choice, note it in the commit body, flag it.
