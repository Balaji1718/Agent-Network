import json
import sys
from types import SimpleNamespace

import groq
import httpx
import psycopg
from pydantic import SecretStr

from scripts import verify_services


def test_groq_uses_versioned_routes_once_and_runs_moderation_after_generation_failure(
    monkeypatch, capsys
):
    generation = "openai/gpt-oss-20b"
    moderation = "openai/gpt-oss-safeguard-20b"
    api_key = "synthetic-test-key"
    settings = SimpleNamespace(
        groq_api_key=SecretStr(api_key),
        groq_base_url="https://api.groq.com/openai/v1",
        groq_llm_model=generation,
        groq_moderation_model=moderation,
    )
    calls = []

    def respond(request):
        assert request.url.host == "api.groq.com"
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={
                "object": "list",
                "data": [{"id": model, "object": "model", "created": 0, "owned_by": "test"}
                         for model in (generation, moderation)],
            })
        body = json.loads(request.content)
        if body["model"] == generation:
            assert body["response_format"]["json_schema"]["strict"] is True
            return httpx.Response(404, json={
                "error": {"code": "unknown_url", "message": f"Unsafe body: {api_key}"},
            })
        assert body["model"] == moderation
        assert body["response_format"]["json_schema"]["strict"] is False
        return httpx.Response(200, json={
            "id": "test", "created": 0, "model": moderation, "object": "chat.completion",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": '{"violation": false}',
            }}],
        })

    original_client = groq.Groq

    def mock_client(**kwargs):
        return original_client(http_client=httpx.Client(transport=httpx.MockTransport(respond)), **kwargs)

    monkeypatch.setattr(verify_services.groq, "Groq", mock_client)
    monkeypatch.setattr(verify_services, "LocalSettings", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["verify_services", "--service", "groq"])

    assert verify_services.main() == 1
    assert calls == [
        ("GET", "/openai/v1/models"),
        ("POST", "/openai/v1/chat/completions"),
        ("POST", "/openai/v1/chat/completions"),
    ]
    output = capsys.readouterr().out
    assert "Groq generation failed. HTTP 404 (unknown_url)" in output
    assert "Groq content moderation passed" in output
    assert api_key not in output
    assert "Unsafe body" not in output


def test_rejected_cohere_key_blocks_inference(monkeypatch, capsys):
    settings = SimpleNamespace(cohere_api_key=SecretStr("synthetic-test-key"))

    def official_check(url, **kwargs):
        assert url == "https://api.cohere.com/v1/check-api-key"
        assert kwargs["follow_redirects"] is False
        return httpx.Response(200, json={"valid": False}, request=httpx.Request("POST", url))

    def inference(*args, **kwargs):
        raise AssertionError("Inference should be skipped for a rejected key")

    monkeypatch.setattr(verify_services.httpx, "post", official_check)
    monkeypatch.setattr(verify_services, "check_embeddings", inference)
    monkeypatch.setattr(verify_services, "check_rerank", inference)
    monkeypatch.setattr(verify_services, "LocalSettings", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["verify_services", "--service", "cohere"])

    assert verify_services.main() == 1
    output = capsys.readouterr().out
    assert "HTTP 200 with valid=false" in output
    assert "Cohere embeddings blocked" in output
    assert "Cohere reranking blocked" in output


def test_postgres_certificate_details_never_dump_exception_text():
    error = psycopg.OperationalError("SSL error: certificate verify failed; password=synthetic")

    assert verify_services.describe_error(error) == (
        "TLS certificate validation failed. Check the Supabase CA and sslrootcert"
    )
