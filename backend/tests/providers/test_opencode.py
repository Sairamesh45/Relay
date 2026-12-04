"""Unit tests for OpenCode Zen provider adapter."""

import httpx
import pytest

from app.providers.adapters.opencode import OpenCodeProvider
from app.providers.exceptions import InvalidCredentialsError, RateLimitError
from app.providers.manager import ProviderManager
from app.schemas.chat import ChatCompletionRequest, ChatMessage
from app.services.routing.free_models import FREE_MODEL_IDS, is_free_model_allowed


def test_opencode_provider_registration_and_aliases():
    manager = ProviderManager()
    assert manager.is_supported("opencode") is True
    assert manager.is_supported("opencode-zen") is True
    assert manager.is_supported("opencode_zen") is True
    provider = manager.get_provider("opencode")
    assert provider.provider_id == "opencode"
    assert provider.provider_info.name == "OpenCode"
    assert provider.provider_info.docs_url == "https://opencode.ai/docs/zen/"


@pytest.mark.asyncio
async def test_opencode_validate_credentials_success_and_401():
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://opencode.ai/zen/v1/models"
        auth = request.headers.get("authorization")
        if auth == "Bearer oc_sk_valid_key":
            return httpx.Response(200, json={"object": "list", "data": []})
        return httpx.Response(401, json={"error": {"message": "Invalid credential"}})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenCodeProvider(http_client=client)
        assert await adapter.validate_credentials("oc_sk_valid_key") is True
        with pytest.raises(InvalidCredentialsError) as exc_info:
            await adapter.validate_credentials("oc_sk_bad_key")
        assert "oc_sk_bad_key" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_opencode_list_models_filters_non_chat_completions():
    mock_response = {
        "object": "list",
        "data": [
            {
                "id": "big-pickle",
                "name": "Big Pickle",
                "description": "Reasoning model",
                "modalities": {"input": ["text"], "output": ["text"]},
                "capabilities": {
                    "tools": {"supported": True},
                    "reasoning": {"supported": True},
                    "structured_output": True,
                },
                "limit": {"context": 200000, "output": 32000},
                "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}},
                "api": {"chat-completions": {"base_url": "https://opencode.ai/inference/openai/v1"}},
            },
            {
                "id": "claude-sonnet-5",
                "name": "Claude Sonnet 5",
                "api": {"messages": {"base_url": "https://opencode.ai/zen/v1"}},
            },
            {
                "id": "gpt-5.5",
                "name": "GPT-5.5",
                "api": {"responses": {"base_url": "https://opencode.ai/zen/v1"}},
            },
            {
                "id": "text-embedding-3-small",
                "name": "Embedding",
                "api": {"embeddings": {"base_url": "https://opencode.ai/zen/v1"}},
            },
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=mock_response)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenCodeProvider(http_client=client)
        models = await adapter.list_models("oc_sk_valid_key")
        assert len(models) == 1
        m = models[0]
        assert m.id == "big-pickle"
        assert m.provider == "opencode"
        assert m.context_window == 200000
        assert m.supports_tools is True
        assert m.supports_streaming is True
        assert m.pricing is not None
        assert m.pricing["is_free"] is True
        assert m.metadata["supports_reasoning"] is True


@pytest.mark.asyncio
async def test_opencode_chat_completion_and_reasoning_preserved():
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://opencode.ai/zen/v1/chat/completions"
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-oc-1",
                "created": 1700000000,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "OK",
                            "reasoning_content": "Thinking step",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenCodeProvider(http_client=client)
        req = ChatCompletionRequest(
            model="opencode:big-pickle",
            messages=[ChatMessage(role="user", content="Say ok")],
        )
        res = await adapter.create_chat_completion("oc_sk_valid_key", req, "big-pickle")
        assert res.choices[0].message.content == "OK"
        assert res.choices[0].message.reasoning_content == "Thinking step"
        assert res.usage is not None
        assert res.usage.total_tokens == 7


@pytest.mark.asyncio
async def test_opencode_stream_chat_completion():
    sse_body = (
        'data: {"id":"chatcmpl-oc-s1","created":1700000000,"choices":[{"index":0,"delta":{"role":"assistant","content":"Hello"}}]}\n\n'
        'data: {"id":"chatcmpl-oc-s1","created":1700000000,"choices":[{"index":0,"delta":{"content":"!"},"finish_reason":"stop"}],"usage":{"prompt_tokens":4,"completion_tokens":2,"total_tokens":6}}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse_body.encode(), headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenCodeProvider(http_client=client)
        req = ChatCompletionRequest(
            model="opencode:big-pickle",
            messages=[ChatMessage(role="user", content="Hi")],
            stream=True,
        )
        chunks = [c async for c in adapter.stream_chat_completion("oc_sk_valid_key", req, "big-pickle")]
        assert len(chunks) == 2
        assert chunks[0].choices[0].delta.content == "Hello"
        assert chunks[1].choices[0].delta.content == "!"
        assert chunks[1].usage is not None
        assert chunks[1].usage.total_tokens == 6


@pytest.mark.asyncio
async def test_opencode_429_free_usage_limit_error_mapped():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "type": "error",
                "error": {
                    "type": "FreeUsageLimitError",
                    "message": "Free usage limit reached.",
                },
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenCodeProvider(http_client=client)
        req = ChatCompletionRequest(
            model="opencode:big-pickle",
            messages=[ChatMessage(role="user", content="Hi")],
        )
        with pytest.raises(RateLimitError) as exc_info:
            await adapter.create_chat_completion("oc_sk_secret_key", req, "big-pickle")
        assert exc_info.value.status_code == 429
        assert "oc_sk_secret_key" not in str(exc_info.value)


def test_opencode_free_models_registry_exact_matching():
    expected_free = {
        "big-pickle",
        "deepseek-v4.1-flash-free",
        "flint-40b-free",
        "hy4-flash-free",
        "iceman-free",
        "mimo-v2.6-flash-free",
        "nemotron-3.5-lightning-free",
        "nemotron-3.5-super-vl-free",
        "seaglass-alpha-free",
        "tidepool-alpha-free",
    }
    assert FREE_MODEL_IDS["opencode"] == expected_free
    for model_id in expected_free:
        assert is_free_model_allowed("opencode", model_id) is True

    # Paid variants and arbitrary -free names must not be classified as free
    assert is_free_model_allowed("opencode", "deepseek-v4.1-flash") is False
    assert is_free_model_allowed("opencode", "deepseek-v4-pro") is False
    assert is_free_model_allowed("opencode", "arbitrary-model-free") is False

    # Existing providers remain unaffected
    assert is_free_model_allowed("groq", "llama-3.1-8b-instant") is True
    assert is_free_model_allowed("gemini", "gemini-3.8-flash") is True
    assert is_free_model_allowed("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free") is True
