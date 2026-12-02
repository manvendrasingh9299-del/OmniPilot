"""A loopback HTTP server that imitates LLM provider APIs and records what it receives."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def ollama_chat(text, prompt_tokens=11, eval_tokens=7):
    return {"model": "m", "message": {"role": "assistant", "content": text},
            "prompt_eval_count": prompt_tokens, "eval_count": eval_tokens, "done": True}


def anthropic_msg(text, i=21, o=9):
    return {"id": "msg_1", "type": "message", "role": "assistant", "stop_reason": "end_turn",
            "content": [{"type": "text", "text": text}], "usage": {"input_tokens": i, "output_tokens": o}}


def openai_chat(text, i=31, o=5):
    return {"choices": [{"index": 0, "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": i, "completion_tokens": o}}


class FakeLLMServer:
    """``script[path]`` is a list of ``(status, body, headers)``; the last entry repeats."""

    def __init__(self):
        self.requests = []
        self.script = {}
        self.delay = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _serve(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                outer.requests.append({"method": method, "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "json": body})
                if outer.delay:
                    time.sleep(outer.delay)
                queue = outer.script.get(self.path) or [(404, {"error": "no script"}, {})]
                status, payload, headers = queue.pop(0) if len(queue) > 1 else queue[0]
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def do_POST(self):
                self._serve("POST")

            def do_GET(self):
                self._serve("GET")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    @property
    def url(self):
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def reply(self, path, *items):
        self.script[path] = [i if isinstance(i, tuple) else (200, i, {}) for i in items]
        return self

    def count(self, path):
        return sum(1 for r in self.requests if r["path"] == path)
