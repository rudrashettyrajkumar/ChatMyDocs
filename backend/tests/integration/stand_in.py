"""A local HTTP server that speaks for the remote services: OpenRouter, Groq and
Upstash. Everything else runs for real in these tests: the chat client, the Redis client,
PDF parsing, chunking and Qdrant (in-memory mode). Only the embedding model is replaced
by word counts, because loading it is slow."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from backend.utils.embeddings import EMBED_DIM

# Written the way gpt-oss cites.
ANSWER = "The policy allows refunds within thirty days【1】."


def word_vector(text: str) -> list[float]:
    """Texts with the same words are similar: enough to search with, and quick."""
    vector = [0.0] * EMBED_DIM
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % EMBED_DIM] += 1.0
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]


class StandIn:
    def __init__(self) -> None:
        self.models_called: list[str] = []
        self.chat_requests: list[dict] = []
        self.failing: dict[str, int] = {}  # {model id: the status it answers with}
        self.calls: list[tuple[str, str]] = []  # (model, key) of every request
        self.redis: dict = {}
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.startswith("/v1/") and outer._refused(self, body["model"]):
                    return
                if self.path == "/v1/chat/completions":
                    outer._chat(self, body)
                elif self.path == "/pipeline":
                    self._json([{"result": outer._redis(command)} for command in body])
                else:
                    self._json({"result": outer._redis(body)})

            def _json(self, payload, status=200):
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _refused(self, handler, model: str) -> bool:
        key = handler.headers["Authorization"].removeprefix("Bearer ")
        self.calls.append((model, key))
        if status := self.failing.get(model):
            # Providers do repeat the key in their errors.
            handler._json({"error": {"code": status, "message": f"bad key {key}"}}, status=status)
        return bool(status)

    def _chat(self, handler, body: dict) -> None:
        model = body["model"]
        self.models_called.append(model)
        self.chat_requests.append(body)
        base = {"id": "c1", "created": 1, "model": model}
        if not body.get("stream"):
            question = body["messages"][-1]["content"].split('"""')[1].strip()
            content = json.dumps({"route": "full", "queries": [question, question + " policy"]})
            message = {"role": "assistant", "content": content}
            choice = {"index": 0, "message": message, "finish_reason": "stop"}
            usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
            handler._json(
                {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
            )
            return
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(b": OPENROUTER PROCESSING\n\n")
        deltas = [{"role": "assistant", "content": ""}]
        deltas += [{"content": word} for word in re.findall(r"\S+\s*", ANSWER)]
        for i, delta in enumerate([*deltas, {}]):
            finish = "stop" if i == len(deltas) else None
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            chunk = {**base, "object": "chat.completion.chunk", "choices": [choice]}
            handler.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        handler.wfile.write(b"data: [DONE]\n\n")

    def _redis(self, command: list[str]):
        name, key, *args = command
        with self._lock:
            db = self.redis
            if name == "GET":
                return db.get(key)
            if name == "SCAN":
                return ["0", [k for k in db if fnmatch.fnmatchcase(k, args[1])]]
            if name == "SET":
                db[key] = args[0]
                return "OK"
            if name == "INCR":
                db[key] = str(int(db.get(key, 0)) + 1)
                return int(db[key])
            if name == "DEL":
                return int(db.pop(key, None) is not None)
            if name == "HSET":
                db.setdefault(key, {}).update(zip(args[::2], args[1::2], strict=True))
                return 1
            if name == "HSETNX":
                record = db.setdefault(key, {})
                if args[0] in record:
                    return 0
                record[args[0]] = args[1]
                return 1
            if name == "HGETALL":
                return [part for item in db.get(key, {}).items() for part in item]
            if name == "SADD":
                db[key] = sorted({*db.get(key, []), *args})
                return 1
            if name == "SREM":
                db[key] = [x for x in db.get(key, []) if x not in args]
                return 1
            if name == "SMEMBERS":
                return db.get(key, [])
            if name in ("LPUSH", "RPUSH"):
                items = db.get(key, [])
                db[key] = [*reversed(args), *items] if name == "LPUSH" else [*items, *args]
                return len(db[key])
            if name in ("LRANGE", "LTRIM"):
                start, stop = int(args[0]), int(args[1])
                window = db.get(key, [])[start : None if stop == -1 else stop + 1]
                if name == "LRANGE":
                    return window
                db[key] = window
                return "OK"
            if name == "EXPIRE":
                return 1
        raise ValueError(name)
