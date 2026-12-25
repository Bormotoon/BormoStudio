from pathlib import Path

from studio.llm.providers import LlamaProvider, parse_json_response


def test_cache_key_includes_model_prompt_and_grammar(tmp_path: Path) -> None:
    first = LlamaProvider("http://localhost", "a", tmp_path)._cache_path("prompt", None)
    changed_model = LlamaProvider("http://localhost", "b", tmp_path)._cache_path("prompt", None)
    changed_grammar = LlamaProvider("http://localhost", "a", tmp_path)._cache_path(
        "prompt", "root ::= object"
    )
    assert len({first, changed_model, changed_grammar}) == 3


def test_json_response_accepts_plain_and_fenced_json() -> None:
    assert parse_json_response('{"ok": true}') == {"ok": True}
    assert parse_json_response('```json\n{"ok": true}\n```') == {"ok": True}


def test_requests_ask_thinking_templates_to_answer_directly(monkeypatch) -> None:
    bodies: list[dict] = []

    def request(self: LlamaProvider, body: dict) -> str:
        bodies.append(body)
        return "answer"

    monkeypatch.setattr(LlamaProvider, "_request", request)
    assert LlamaProvider("http://localhost", "a").complete("prompt") == "answer"
    assert bodies[0]["chat_template_kwargs"] == {"enable_thinking": False}


def test_provider_reuses_http_keep_alive_connection() -> None:
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    client_ports: list[int] = []
    request_count = [0]

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:  # noqa: N802
            request_count[0] += 1
            client_ports.append(self.client_address[1])
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        from studio.llm.providers import RequestOptions

        provider = LlamaProvider(
            f"http://127.0.0.1:{port}",
            "local",
            options=RequestOptions(watchdog=False),
        )
        for i in range(3):
            assert provider.complete(f"hello {i}") == "ok"
        assert request_count[0] == 3
        # All 3 HTTP/1.1 requests reused the exact same TCP client port.
        assert len(set(client_ports)) == 1
    finally:
        server.shutdown()
        server.server_close()
