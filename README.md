# DocChat — Chat with your PDFs, with real citations

Upload a PDF, ask a question, get a streamed answer with **page-level citations** —
click one and it opens the exact passage it came from. Built to answer the question
every non-technical client actually has about "AI chatbots for my documents": *how do
I know it isn't making this up?*

---

## Why this exists

Most "chat with your PDF" demos either hallucinate confidently or dodge every
question with "I don't have enough information." DocChat is built around one rule:
**every claim in an answer carries a `[n]` citation back to a real chunk of the
source document**, and when the documents genuinely don't cover a question, it says
so instead of guessing.

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│  FRONTEND — React (Vite + Tailwind) on Cloudflare Pages (free)  │
│  Dropzone upload · ingest progress · SSE chat · citations panel │
└──────────────────────────┬──────────────────────────────────────┘
                           │ HTTPS + SSE
┌──────────────────────────▼──────────────────────────────────────┐
│  BACKEND — FastAPI on Render (plain Python asyncio, no         │
│  LangChain) · email/password auth · own HS256 JWT               │
└───┬──────────────┬──────────────┬──────────────┬────────────────┘
    │              │              │              │
┌───▼──────┐ ┌─────▼────┐ ┌───────▼────┐ ┌────────▼────────┐
│   Groq   │ │OpenRouter│ │  pgvector  │ │  Upstash Redis  │
│(answers) │ │(fallback │ │  on Neon,  │ │ (chat history + │
│          │ │or own key│ │ or Qdrant  │ │  rate limits)   │
└──────────┘ └──────────┘ └────────────┘ └─────────────────┘
```

PDF → PyMuPDF parse (the file itself is never stored) → token-aware chunking →
embeddings made on the server's own CPU → vector store. A question goes through a lightweight rewrite step,
multi-query retrieval fused with **Reciprocal Rank Fusion (RRF)**, then a streamed,
citation-grounded answer.

## Engineering highlights

- **RRF multi-query retrieval** — the rewriter expands one question into 2–4
  standalone search queries (handles follow-ups like "what about page 5?"), and
  their results are fused with Reciprocal Rank Fusion rather than picked from a
  single top-k — meaningfully more robust than naive single-query retrieval.
- **SSE hardening** — heartbeats keep idle connections alive through proxies,
  monotonic sequence IDs on every token so a client can detect gaps, and every
  failure mode (guardrail block, LLM timeout, embedding failure) resolves to a
  valid terminal SSE event, never a hung connection or a raw stack trace.
- **A free demo that cannot cost money by mistake** — visitors without a key use the
  site's keys, with free models only. The check sits right before every request, startup
  fails on a paid demo model, and a daily cap plus a limit per visitor protect the quota.
  When a model is busy, the next free one takes over.
- **Bring your own key** — a visitor can use an OpenRouter or Groq key and choose the
  model. The key is saved only in the browser, sent with each question and never stored on the
  server. Tests check that it never reaches logs, Redis, Postgres or a reply.
- **Local embeddings** — `bge-small-en-v1.5` (int8 ONNX, 34 MB) runs on the CPU, so
  uploading and searching need no key and have no provider quota.
- **Injection/jailbreak guardrail** — a zero-cost regex rail runs *before* any
  model call; a blocked message never reaches an LLM and is never written to
  chat history, so a prompt-injection attempt can't poison future turns.
- **Session isolation + orphan cleanup** — every vector search carries a
  tenant filter keyed on the authenticated account, so one user can never see
  another's documents; a daily job sweeps any ingestion that crashed before it
  could be recorded against an account, so failed uploads never leak as
  permanent, invisible storage.

- **Guests leave nothing behind** — "Try it with a sample document" creates a guest
  account. It ends after 24 hours and is then deleted with its files, chats and vectors, by
  the server while it is awake and by a daily job, so usually within two days. Registered
  accounts are never deleted automatically.

## Measured, not made up

Measured on the live demo (https://docchat-98q.pages.dev) on 25 December 2026, single runs
in a browser, on free hosting and free models:

| Metric | Measured value |
|---|---|
| Sample document open and ready, server awake | **~8 s** |
| Same, after the free server had gone to sleep | **~35 s** |
| Question → complete, cited answer | **~2 s** |

At Render's 0.1 CPU limit, simulated locally, an uploaded PDF takes about 6 s a page.

(Re-run yourself: `./scripts/smoke.sh <backend-url>` prints the live upload/chat
timeline; see `docs/CASE-STUDY.md` for the measurement method.)

## Local setup

**Prerequisites:** Python 3.12, Node 22+, and a `.env` with real credentials (see
`.env.example` — Upstash Redis and a vector store; Groq and OpenRouter keys are optional
and only needed for the demo mode).

**Vector store:** `VECTOR_STORE=pgvector` with a `DATABASE_URL` uses Postgres; the app
creates its table. `VECTOR_STORE=qdrant`, the default, uses Qdrant. The public demo is set
up for pgvector on a free Neon database, because Qdrant Cloud asked for a payment card in
December 2026 even for its free cluster. The same tests run against both.

```bash
# Backend
cd DocChat
python -m venv .venv && .venv/bin/pip install --require-hashes -r requirements-dev.lock
.venv/bin/python -m backend.utils.local_embeddings models   # once: the embedding model
.venv/bin/uvicorn backend.main:app --reload --port 8000
# → curl http://localhost:8000/health

# Frontend
cd frontend
npm install
npm run dev
# → http://localhost:5173
```

Tests: `.venv/bin/pytest` and `.venv/bin/ruff check .`; `npm test` in `frontend/`.
`backend/tests/integration` runs the real app, PDF parser and an in-memory Qdrant against
a local stand-in for the remote APIs. No test calls a live API. Set
`TEST_DATABASE_URL` to a Postgres with pgvector to run the vector store tests there too.

## Limitations & next steps

- **No OCR** — scanned/image-only PDFs are rejected with a clear message, not
  silently mis-parsed. Real OCR (e.g. an external service) is a natural v2 add.
- **English only** — the embedding model, the chunker and the prompts aren't tuned for other languages yet.
- **No reranker** — retrieval quality comes from RRF fusion over multiple
  rewritten queries, not a cross-encoder reranking pass. Works well at this
  document scale; a reranker would be the next lever for larger corpora.
- **No LangChain/agent framework** — a deliberate choice (see
  `docs/CASE-STUDY.md`), not a limitation, but worth calling out for anyone
  expecting one.

## Stack

FastAPI · Postgres with pgvector (or Qdrant) · Upstash Redis · Groq and OpenRouter over
plain HTTP · `bge-small-en-v1.5` on ONNX Runtime · PyMuPDF · React 18 + Vite + Tailwind · Render ·
Cloudflare Pages. Full design: `docs/ARCHITECTURE.md`. Case study for the
non-technical version: `docs/CASE-STUDY.md`.
