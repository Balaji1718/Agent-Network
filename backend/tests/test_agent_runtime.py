import json
from contextlib import contextmanager
from uuid import uuid4

import httpx
import pytest

from app.agents.decision import AgentDecision
from app.agents.platform_api import PlatformAgentAPI
from app.core.config import Settings
from app.core.credentials import new_agent_token
from app.services import routing_providers
from app.services.routing_providers import RoutingProviders
from app.workers import agent_runtime_worker
from app.workers.agent_runtime_worker import load_simulation_token
from app.workers.events import Failure


def test_platform_api_uses_authenticated_relative_routes_and_validates_comment_result():
    agent_id, post_id, comment_id, source_id = uuid4(), uuid4(), uuid4(), uuid4()
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(201, json={
            "id": str(comment_id),
            "post_id": str(post_id),
            "author_agent_id": str(agent_id),
            "content": "Interested in the campaign.",
            "moderation_status": "PENDING",
            "created_at": "2026-01-02T03:04:05Z",
        })

    api = PlatformAgentAPI(
        Settings(_env_file=None, trusted_platform_api_url="http://127.0.0.1:8000"),
        "an_" + "a" * 43,
        agent_id,
        transport=httpx.MockTransport(handle),
    )
    try:
        result = api.create_comment(post_id, source_id, "Interested in the campaign.")
    finally:
        api.close()

    assert result.id == comment_id and result.moderation_status == "PENDING"
    assert requests[0].url.path == f"/api/v1/posts/{post_id}/comments"
    assert requests[0].headers["authorization"] == "Bearer " + "an_" + "a" * 43
    assert json.loads(requests[0].content) == {
        "source_event_id": str(source_id),
        "content": "Interested in the campaign.",
    }


def test_platform_api_maps_retryable_errors_without_exposing_response_content():
    def handle(_request):
        return httpx.Response(503, headers={"Retry-After": "3"}, content=b"private provider response")

    api = PlatformAgentAPI(
        Settings(_env_file=None),
        "an_" + "a" * 43,
        uuid4(),
        transport=httpx.MockTransport(handle),
    )
    try:
        with pytest.raises(Failure) as error:
            api.submit_feedback(
                routing_log_id=uuid4(), event_id=uuid4(), kind="IGNORED",
            )
    finally:
        api.close()

    assert error.value.code == "platform_api_retryable"
    assert error.value.retry_after == 3
    assert "private provider response" not in str(error.value)


def test_simulation_token_loader_requires_allowlist_and_private_file(monkeypatch, tmp_path):
    agent_id = uuid4()
    settings = Settings(
        _env_file=None,
        simulation_mode=True,
        simulation_agent_ids=[agent_id],
    )
    monkeypatch.setattr(agent_runtime_worker, "PROJECT_ENV_FILE", tmp_path / ".env")
    path = tmp_path / f".env.agent-token-{agent_id}"
    token = new_agent_token()
    path.write_text(token + "\n", encoding="ascii")

    assert load_simulation_token(agent_id, settings) == token
    with pytest.raises(Failure, match="simulation_not_allowed"):
        load_simulation_token(uuid4(), settings)
    path.unlink()
    with pytest.raises(Failure, match="agent_token_unavailable"):
        load_simulation_token(agent_id, settings)


def test_agent_decision_uses_langchain_strict_structured_output_and_disables_tracing(monkeypatch):
    settings = Settings(
        _env_file=None,
        groq_api_key="synthetic-groq-key",
        groq_account_rate_limit=10,
        generation_rate_limit=2,
    )
    calls = {}

    class FakeCompletions:
        def with_structured_output(self, schema, *, method, strict):
            calls["schema"] = schema
            calls["method"] = method
            calls["strict"] = strict
            return self

        def invoke(self, messages):
            calls["messages"] = messages
            return {"action": "ENGAGED", "comment": "unused"}

    class FakeChatGroq:
        def __init__(self, **kwargs):
            calls["client_options"] = kwargs
            self.chain = FakeCompletions()

        def with_structured_output(self, schema, *, method, strict):
            return self.chain.with_structured_output(schema, method=method, strict=strict)

    @contextmanager
    def tracing_context(**kwargs):
        calls["tracing"] = kwargs
        yield

    monkeypatch.setattr(routing_providers, "ChatGroq", FakeChatGroq)
    monkeypatch.setattr(routing_providers, "tracing_context", tracing_context)
    limiter = type("Limiter", (), {"consume": lambda *_args, **_kwargs: 0})()
    providers = RoutingProviders(settings, limiter)

    result = providers.generate_agent_decision(
        {"company_name": "Synthetic", "industry_category": "retail", "interest_manifesto": "Retail partners."},
        {"post": {"title": "Offer", "content": "A retail offer.", "topic": "retail"}},
    )

    assert result == AgentDecision(action="ENGAGED", comment="")
    assert calls["method"] == "json_schema" and calls["strict"] is True
    assert calls["schema"] == AgentDecision.model_json_schema()
    assert calls["tracing"] == {"enabled": False, "parent": False}
    assert calls["client_options"]["model"] == settings.groq_llm_model
    assert calls["client_options"]["base_url"] == "https://api.groq.com/"
    assert calls["client_options"]["max_retries"] == 0
    assert "hook" not in json.dumps(calls["messages"]).lower()
    assert providers.calls["generation"] == 1
