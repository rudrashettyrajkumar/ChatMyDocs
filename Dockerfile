# Featherweight image — slim base, no build of native ML deps.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

# The embedding model (34 MB, pinned by hash) and the token counter's word list. Without
# them in the image, every cold start would download them again.
ENV LOCAL_MODEL_DIR=/opt/models TIKTOKEN_CACHE_DIR=/opt/tiktoken
COPY backend/utils/local_embeddings.py /tmp/
RUN python /tmp/local_embeddings.py /opt/models && rm /tmp/local_embeddings.py \
    && python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"

COPY backend ./backend
# The app user cannot write bytecode, so without this every cold start compiles it again.
RUN python -m compileall -q backend

# Run as a non-root user.
RUN useradd --create-home --uid 1000 appuser
USER appuser

EXPOSE 8000

# Single uvicorn worker — Railway Hobby is a small container. `exec` form via
# sh -c so Railway's injected $PORT is honoured (default 8000 locally) while
# uvicorn replaces the shell as PID 1's child and receives SIGTERM directly —
# a clean shutdown on Railway redeploys.
CMD ["sh", "-c", "exec uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
