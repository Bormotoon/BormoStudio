import io
import json
from pathlib import Path

import pytest

import studio.llm.providers as providers
from studio.llm.retries import JsonRequestBudget


def test_cache_persists_and_endpoint_identity(tmp_path: Path, monkeypatch) -> None:
    calls = []

    def request(req, **kwargs):
        calls.append(req.full_url)
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": "answer"}}]}).encode())

    monkeypatch.setattr(providers, "urlopen", request)
    provider = providers.LlamaProvider("http://localhost:8080", "local", tmp_path)
    assert provider.complete("prompt") == "answer"
    assert (
        providers.LlamaProvider("http://localhost:8080/", "local", tmp_path).complete("prompt")
        == "answer"
    )
    assert len(calls) == 1
    assert (
        providers.LlamaProvider("http://localhost:9090", "local", tmp_path).complete("prompt")
        == "answer"
    )
    assert len(calls) == 2
    assert not list(tmp_path.glob("*.tmp"))


def test_empty_response_is_not_cached(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        providers,
        "urlopen",
        lambda *a, **kw: io.BytesIO(b'{"choices":[{"message":{"content":null}}]}'),
    )
    provider = providers.LlamaProvider("http://localhost:8080", "local", tmp_path)
    with pytest.raises(ValueError, match="no text"):
        provider.complete("prompt")
    assert not list(tmp_path.iterdir())


def test_json_retry_replaces_invalid_cached_response(tmp_path: Path, monkeypatch) -> None:
    answers = iter(["broken JSON", '{"ok": true}'])
    calls = []

    def request(*args, **kwargs):
        calls.append(1)
        return io.BytesIO(
            json.dumps({"choices": [{"message": {"content": next(answers)}}]}).encode()
        )

    monkeypatch.setattr(providers, "urlopen", request)
    provider = providers.LlamaProvider("http://localhost:8080", "local", tmp_path)
    provider.complete("prompt")
    assert JsonRequestBudget().request(provider, "prompt") == {"ok": True}
    assert len(calls) == 2
    assert provider.complete("prompt") == '{"ok": true}'


def test_timeout_retries_use_configured_timeout_without_caching_failure(tmp_path, monkeypatch):
    calls = []

    def request(*args, **kwargs):
        calls.append(kwargs["timeout"])
        if len(calls) == 1:
            raise TimeoutError("timed out")
        return io.BytesIO(b'{"choices":[{"message":{"content":"{\\"ok\\":true}"}}]}')

    monkeypatch.setattr(providers, "urlopen", request)
    provider = providers.LlamaProvider("http://localhost:8080", "local", tmp_path, timeout_s=7.5)
    budget = JsonRequestBudget()
    assert budget.request(provider, "prompt") == {"ok": True}
    assert calls == [7.5, 7.5]
    assert budget.retries_used == 1
    provider.complete("prompt")
    assert len(calls) == 2


def test_base_url_normalization_with_and_without_v1(tmp_path: Path, monkeypatch) -> None:
    urls: list[str] = []

    def request(req, **kwargs):
        urls.append(req.full_url)
        return io.BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')

    monkeypatch.setattr(providers, "urlopen", request)
    for base in (
        "http://localhost:8080",
        "http://localhost:8080/",
        "http://localhost:8080/v1",
        "http://localhost:8080/v1/",
    ):
        p = providers.LlamaProvider(base, "local", None)
        assert p.complete("hello") == "ok"
    assert urls == ["http://localhost:8080/v1/chat/completions"] * 4
    p_proxy = providers.LlamaProvider("http://host/api/v1", "local", None)
    assert p_proxy.complete("hello") == "ok"
    assert urls[-1] == "http://host/api/v1/chat/completions"


def test_thinking_kwargs_fallback_and_http_error_body_preserved(monkeypatch) -> None:
    from urllib.error import HTTPError

    payloads: list[dict[str, object]] = []

    def request(req, **kwargs):
        data = json.loads(req.data.decode("utf-8"))
        payloads.append(data)
        if "chat_template_kwargs" in data:
            raise HTTPError(
                req.full_url, 400, "Bad Request", {},  # type: ignore[arg-type]
                io.BytesIO(b'{"error":"unknown field chat_template_kwargs"}'),
            )
        return io.BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')

    monkeypatch.setattr(providers, "urlopen", request)
    provider = providers.LlamaProvider("http://localhost:8080/v1", "local", None)
    assert provider.complete("first") == "ok"
    assert "chat_template_kwargs" in payloads[0]
    assert "chat_template_kwargs" not in payloads[1]
    # Remembered for subsequent requests on this instance.
    assert provider.complete("second") == "ok"
    assert "chat_template_kwargs" not in payloads[2]

    def fail_400(req, **kwargs):
        raise HTTPError(
            req.full_url, 400, "Bad Request", {},  # type: ignore[arg-type]
            io.BytesIO(b'{"error":"model not found"}'),
        )

    monkeypatch.setattr(providers, "urlopen", fail_400)
    with pytest.raises(HTTPError, match="model not found"):
        provider.complete("third")


def test_json_request_budget_is_thread_safe() -> None:
    from concurrent.futures import ThreadPoolExecutor

    class _CountingProvider:
        def complete(self, prompt: str, **_kwargs: object) -> str:
            return '{"ok": true}'

    budget = JsonRequestBudget(retries=0, remaining=100)
    provider = _CountingProvider()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda i: budget.request(provider, f"p{i}"), range(64)))
    assert len(results) == 64
    assert budget.attempts == 64
