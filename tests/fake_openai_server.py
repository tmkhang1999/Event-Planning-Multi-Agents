"""A tiny OpenAI-compatible HTTP server for tests: records each request and answers with a reply the test sets.

reply(body) returns the assistant message dict (content and optional tool_calls) for a chat request, or
{"status": 401, "error": {...}} to answer with an API error. embed_status, when set, fails embedding calls.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class FakeOpenAIServer:
    def __init__(self, reply):
        self.reply, self.requests, self.embed_status = reply, [], None
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.requests.append((self.path, body))
                status = 200
                if self.path.endswith("/embeddings") and server.embed_status:
                    status, out = server.embed_status, {"error": {"code": "invalid_api_key", "message": "bad key"}}
                elif self.path.endswith("/embeddings"):
                    # one text or a list of texts; a local server is sent one text per request
                    texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
                    out = {"object": "list", "model": body["model"], "usage": {"prompt_tokens": 1, "total_tokens": 1},
                           "data": [{"object": "embedding", "index": i, "embedding": [0.1, 0.2, 0.3]}
                                    for i, _ in enumerate(texts)]}
                elif "status" in (answer := server.reply(body)):
                    status, out = answer["status"], {"error": answer["error"]}
                else:
                    message = {"role": "assistant", "content": None, **answer}
                    out = {"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
                           "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                           "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._httpd.server_port}/v1"
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()
