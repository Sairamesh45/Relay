"""Tests for OpenRouter provider adapter using mocked HTTP responses."""

import httpx
import pytest

from app.providers.adapters.openrouter import OpenRouterProvider
from app.providers.exceptions import (
    InvalidCredentialsError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitError,
)
from app.schemas.chat import ChatCompletionRequest


@pytest.mark.asyncio
async def test_openrouter_validate_credentials_success() -> None:
    """Verify that OpenRouter validates keys via official key-management API (/auth/key)."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer sk-or-v1-valid-key"
        assert str(request.url).endswith("/auth/key")
        return httpx.Response(
            200,
            json={
                "data": {
                    "label": "My Key",
                    "usage": 1.25,
                    "limit": 100.0,
                    "is_free_tier": False,
                }
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenRouterProvider(http_client=client)
        assert await adapter.validate_credentials("sk-or-v1-valid-key") is True


@pytest.mark.asyncio
async def test_openrouter_validate_credentials_invalid_key_401() -> None:
    """Verify that HTTP 401 on /auth/key raises InvalidCredentialsError."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/auth/key")
        return httpx.Response(
            401,
            json={"error": {"code": 401, "message": "Invalid API key"}},
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenRouterProvider(http_client=client)
        with pytest.raises(InvalidCredentialsError):
            await adapter.validate_credentials("sk-or-invalid")


@pytest.mark.asyncio
async def test_openrouter_list_models_normalization() -> None:
    """Verify model discovery, modality parsing, tools detection, and free vs paid pricing."""
    mock_response = {
        "data": [
            {
                "id": "meta-llama/llama-3.3-70b-instruct",
                "name": "Meta: Llama 3.3 70B Instruct",
                "context_length": 131072,
                "architecture": {
                    "modality": "text->text",
                    "tokenizer": "Llama3",
                    "instruct_type": "llama3",
                },
                "pricing": {
                    "prompt": "0.0000004",
                    "completion": "0.0000016",
                    "image": "0",
                    "request": "0",
                },
                "supported_parameters": [
                    "tools",
                    "tool_choice",
                    "max_tokens",
                    "temperature",
                ],
                "description": "State of the art open model.",
            },
            {
                "id": "google/gemini-2.0-flash-exp:free",
                "name": "Google: Gemini 2.0 Flash Experimental (free)",
                "context_length": 1048576,
                "architecture": {
                    "modality": "text+image->text",
                    "tokenizer": "Gemini",
                },
                "pricing": {
                    "prompt": "0",
                    "completion": "0",
                    "image": "0",
                    "request": "0",
                },
                "supported_parameters": [
                    "tools",
                    "temperature",
                ],
            },
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/models")
        return httpx.Response(200, json=mock_response)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenRouterProvider(http_client=client)
        models = await adapter.list_models("sk-or-test")

        # Platform policy filters out paid models and keeps only free-tier models
        assert len(models) == 1

        # Free multimodal model
        gemini = models[0]
        assert gemini.id == "google/gemini-2.0-flash-exp:free"
        assert gemini.context_window == 1048576
        assert "text" in gemini.input_modalities
        assert "image" in gemini.input_modalities
        assert gemini.output_modalities == ["text"]
        assert gemini.supports_tools is True
        assert gemini.pricing is not None
        assert gemini.pricing["is_free"] is True


@pytest.mark.asyncio
async def test_openrouter_rate_limit_429() -> None:
    """Verify rate limit error handling for OpenRouter."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "30"},
            json={"error": {"code": 429, "message": "Key rate limit exceeded"}},
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenRouterProvider(http_client=client)
        with pytest.raises(RateLimitError) as exc_info:
            await adapter.list_models("sk-or-test")
        assert exc_info.value.retry_after == 30.0


@pytest.mark.asyncio
async def test_openrouter_server_error_502() -> None:
    """Verify that HTTP 502 Bad Gateway raises ProviderUnavailableError."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Bad Gateway")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenRouterProvider(http_client=client)
        with pytest.raises(ProviderUnavailableError):
            await adapter.list_models("sk-or-test")


@pytest.mark.asyncio
async def test_openrouter_timeout() -> None:
    """Verify timeout handling for OpenRouter requests."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timeout waiting for OpenRouter")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = OpenRouterProvider(http_client=client)
        with pytest.raises(ProviderTimeoutError):
            await adapter.list_models("sk-or-test")


@pytest.mark.asyncio
async def test_openrouter_preserves_reasoning_when_visible_content_is_empty() -> None:
    """Reasoning-only completions remain observable without changing visible content."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/chat/completions")
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-reasoning",
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "reasoning": "Internal reasoning trace",
                        },
                        "finish_reason": "length",
                    }
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 8,
                    "total_tokens": 12,
                },
            },
        )

    request = ChatCompletionRequest(
        model="auto", messages=[{"role": "user", "content": "Hello"}]
    )
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        response = await OpenRouterProvider(http_client=client).create_chat_completion(
            "sk-or-test", request, "test/reasoning-model"
        )

    message = response.choices[0].message
    assert message.content == ""
    assert message.reasoning_content == "Internal reasoning trace"
    assert response.model_dump()["choices"][0]["message"] == {
        "role": "assistant",
        "content": "",
        "reasoning_content": "Internal reasoning trace",
    }


@pytest.mark.asyncio
async def test_openrouter_stream_preserves_reasoning_content_delta() -> None:
    """Streaming reasoning deltas serialize alongside, not as, visible content."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=(
                'data: {"id":"chunk-1","created":1,"choices":[{"index":0,'
                '"delta":{"reasoning_content":"thinking"},"finish_reason":null}]}\n\n'
                "data: [DONE]\n\n"
            ),
            headers={"content-type": "text/event-stream"},
        )

    request = ChatCompletionRequest(
        model="auto",
        messages=[{"role": "user", "content": "Hello"}],
        stream=True,
    )
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        chunks = [
            chunk
            async for chunk in OpenRouterProvider(
                http_client=client
            ).stream_chat_completion("sk-or-test", request, "test/reasoning-model")
        ]

    assert len(chunks) == 1
    delta = chunks[0].choices[0].delta
    assert delta.content is None
    assert delta.reasoning_content == "thinking"
    assert '"reasoning_content":"thinking"' in chunks[0].model_dump_json()
