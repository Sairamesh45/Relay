"""OpenCode Zen provider adapter integrating with OpenCode's OpenAI-compatible inference API."""

import json
import time
import uuid
from collections.abc import AsyncGenerator
from typing import Any

from app.core.config import get_settings
from app.providers.base import BaseProvider
from app.providers.exceptions import (
    InvalidCredentialsError,
    ProviderRequestError,
)
from app.providers.schemas.model import UnifiedModel
from app.providers.schemas.provider import ProviderInfo
from app.schemas.chat import (
    ChatChoice,
    ChatChunkChoice,
    ChatChunkDelta,
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatResponseMessage,
    CompletionUsage,
)

settings = get_settings()


class OpenCodeProvider(BaseProvider):
    """Adapter for OpenCode Zen models supporting OpenAI Chat Completions."""

    BASE_URL = "https://opencode.ai/zen/v1"

    @property
    def provider_id(self) -> str:
        return "opencode"

    @property
    def provider_info(self) -> ProviderInfo:
        return ProviderInfo(
            id="opencode",
            name="OpenCode",
            description="OpenCode Zen AI gateway providing curated open-weight and frontier chat-completions models.",
            website_url="https://opencode.ai",
            docs_url="https://opencode.ai/docs/zen/",
        )

    def _get_headers(self, api_key: str) -> dict[str, str]:
        """Return official OpenCode Bearer authorization header."""
        return {
            "Authorization": f"Bearer {api_key.strip()}",
            "Accept": "application/json",
        }

    async def validate_credentials(self, api_key: str) -> bool:
        """Validate OpenCode API key against the authenticated /zen/v1/models endpoint."""
        clean_key = api_key.strip()
        if settings.APP_ENV.lower() == "development" and clean_key.startswith(
            ("test_", "mock_", "dev_")
        ):
            return True

        url = f"{self.BASE_URL}/models"
        headers = self._get_headers(clean_key)

        try:
            response = await self._execute_request("GET", url, headers=headers)
        except ProviderRequestError as exc:
            if exc.status_code in (401, 403):
                raise InvalidCredentialsError(
                    "OpenCode API key is invalid or unauthorized",
                    provider=self.provider_id,
                    status_code=exc.status_code,
                ) from exc
            raise

        if response.status_code == 200:
            return True

        if response.status_code in (401, 403):
            raise InvalidCredentialsError(
                "OpenCode API key is invalid or unauthorized",
                provider=self.provider_id,
                status_code=response.status_code,
            )

        raise ProviderRequestError(
            f"Unexpected status code {response.status_code} during OpenCode validation",
            provider=self.provider_id,
            status_code=response.status_code,
        )

    def _get_dev_mock_models(self) -> list[UnifiedModel]:
        return [
            UnifiedModel(
                id="big-pickle",
                provider=self.provider_id,
                name="Big Pickle",
                context_window=200000,
                input_modalities=["text"],
                output_modalities=["text"],
                supports_streaming=True,
                supports_tools=True,
                capabilities_confidence={
                    "context_window": "confirmed",
                    "streaming": "confirmed",
                    "tools": "confirmed",
                },
                pricing={"prompt": "0", "completion": "0", "is_free": True},
                metadata={
                    "description": "Reasoning model for deliberate analysis, multi-step problem solving, and tool use.",
                    "supports_reasoning": True,
                },
            ),
            UnifiedModel(
                id="deepseek-v4.1-flash-free",
                provider=self.provider_id,
                name="DeepSeek V4.1 Flash Free",
                context_window=128000,
                input_modalities=["text"],
                output_modalities=["text"],
                supports_streaming=True,
                supports_tools=True,
                capabilities_confidence={
                    "context_window": "confirmed",
                    "streaming": "confirmed",
                    "tools": "confirmed",
                },
                pricing={"prompt": "0", "completion": "0", "is_free": True},
                metadata={"description": "Free-tier DeepSeek flash model on OpenCode Zen."},
            ),
        ]

    async def list_models(self, api_key: str) -> list[UnifiedModel]:
        """Fetch and normalize OpenCode Zen models supporting chat-completions."""
        clean_key = api_key.strip()
        if settings.APP_ENV.lower() == "development" and clean_key.startswith(
            ("test_", "mock_", "dev_")
        ):
            return self._get_dev_mock_models()

        url = f"{self.BASE_URL}/models"
        headers = self._get_headers(clean_key)

        response = await self._execute_request("GET", url, headers=headers)

        if response.status_code != 200:
            raise ProviderRequestError(
                f"OpenCode model discovery returned unexpected status {response.status_code}",
                provider=self.provider_id,
                status_code=response.status_code,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderRequestError(
                "Failed to parse OpenCode model list JSON response",
                provider=self.provider_id,
            ) from exc

        raw_models = data.get("data")
        if not isinstance(raw_models, list):
            raise ProviderRequestError(
                "Malformed response from OpenCode: 'data' field is missing or not a list",
                provider=self.provider_id,
            )

        models: list[UnifiedModel] = []
        seen_ids: set[str] = set()
        for raw_model in raw_models:
            if not isinstance(raw_model, dict):
                continue

            # Only advertise models that explicitly support the OpenAI chat-completions protocol.
            api_map = raw_model.get("api") or {}
            if not isinstance(api_map, dict) or "chat-completions" not in api_map:
                continue

            normalized = self._normalize_model(raw_model)
            if normalized.id not in seen_ids:
                seen_ids.add(normalized.id)
                models.append(normalized)

        return models

    def _normalize_model(self, raw: dict[str, Any]) -> UnifiedModel:
        """Map raw OpenCode model metadata to UnifiedModel schema."""
        model_id = str(raw.get("id", "unknown"))
        name = str(raw.get("name") or model_id)

        limit = raw.get("limit") or {}
        context_window = limit.get("context")
        if context_window is not None:
            try:
                context_window = int(context_window)
            except (ValueError, TypeError):
                context_window = None

        modalities = raw.get("modalities") or {}
        input_modalities = modalities.get("input") or ["text"]
        output_modalities = modalities.get("output") or ["text"]
        if not isinstance(input_modalities, list):
            input_modalities = ["text"]
        if not isinstance(output_modalities, list):
            output_modalities = ["text"]

        capabilities = raw.get("capabilities") or {}
        tools_cap = capabilities.get("tools") or {}
        supports_tools = bool(
            tools_cap.get("supported") if isinstance(tools_cap, dict) else tools_cap
        )
        reasoning_cap = capabilities.get("reasoning") or {}
        supports_reasoning = bool(
            reasoning_cap.get("supported")
            if isinstance(reasoning_cap, dict)
            else reasoning_cap
        )
        structured_output = bool(capabilities.get("structured_output", False))

        cost_text = (raw.get("cost") or {}).get("text") or {}
        in_price_raw = (cost_text.get("input") or {}).get("price")
        out_price_raw = (cost_text.get("output") or {}).get("price")
        pricing: dict[str, Any] | None = None
        if in_price_raw is not None and out_price_raw is not None:
            try:
                in_val = float(in_price_raw)
                out_val = float(out_price_raw)
                pricing = {
                    "prompt": str(in_price_raw),
                    "completion": str(out_price_raw),
                    "is_free": in_val == 0.0 and out_val == 0.0,
                }
            except (ValueError, TypeError):
                pricing = None

        confidence: dict[str, str] = {
            "context_window": "confirmed" if context_window is not None else "unknown",
            "streaming": "confirmed",
            "tools": "confirmed" if "tools" in capabilities else "unknown",
            "vision": "confirmed" if "image" in input_modalities else "unknown",
            "reasoning": "confirmed" if "reasoning" in capabilities else "unknown",
        }

        metadata: dict[str, Any] = {
            "owned_by": raw.get("owned_by"),
            "created": raw.get("created"),
            "description": raw.get("description"),
            "family": raw.get("family"),
            "max_completion_tokens": limit.get("output"),
            "supports_reasoning": supports_reasoning,
            "structured_output": structured_output,
        }

        return UnifiedModel(
            id=model_id,
            provider=self.provider_id,
            name=name,
            context_window=context_window,
            input_modalities=input_modalities,
            output_modalities=output_modalities,
            supports_streaming=True,
            supports_tools=supports_tools,
            capabilities_confidence=confidence,
            pricing=pricing,
            metadata=metadata,
        )

    def _build_openai_payload(
        self,
        request: ChatCompletionRequest,
        provider_model_id: str,
        stream: bool = False,
    ) -> dict[str, Any]:
        """Translate ChatCompletionRequest into OpenAI-compatible wire payload."""
        messages: list[dict[str, Any]] = []
        for m in request.messages:
            msg: dict[str, Any] = {"role": m.role, "content": m.content}
            if m.name:
                msg["name"] = m.name
            messages.append(msg)

        payload: dict[str, Any] = {
            "model": provider_model_id,
            "messages": messages,
            "stream": stream,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.effective_max_tokens() is not None:
            payload["max_tokens"] = request.effective_max_tokens()
        if request.stop is not None:
            payload["stop"] = request.effective_stop_sequences()
        if request.presence_penalty is not None:
            payload["presence_penalty"] = request.presence_penalty
        if request.frequency_penalty is not None:
            payload["frequency_penalty"] = request.frequency_penalty
        if request.seed is not None:
            payload["seed"] = request.seed
        if getattr(request, "tools", None):
            payload["tools"] = request.tools
        if getattr(request, "tool_choice", None) is not None:
            payload["tool_choice"] = request.tool_choice
        if getattr(request, "response_format", None) is not None:
            payload["response_format"] = request.response_format

        return payload

    async def create_chat_completion(
        self,
        api_key: str,
        request: ChatCompletionRequest,
        provider_model_id: str,
    ) -> ChatCompletionResponse:
        """Execute a non-streaming chat completion request against OpenCode Zen."""
        url = f"{self.BASE_URL}/chat/completions"
        headers = self._get_headers(api_key)
        payload = self._build_openai_payload(request, provider_model_id, stream=False)

        response = await self._execute_request(
            "POST", url, headers=headers, json_data=payload
        )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderRequestError(
                "Failed to parse OpenCode chat completion JSON response",
                provider=self.provider_id,
            ) from exc

        choices: list[ChatChoice] = []
        for i, c in enumerate(data.get("choices", [])):
            msg_data = c.get("message") or {}
            choices.append(
                ChatChoice(
                    index=c.get("index", i),
                    message=ChatResponseMessage(
                        role=msg_data.get("role", "assistant"),
                        content=msg_data.get("content") or "",
                        reasoning_content=(
                            msg_data.get("reasoning_content")
                            or msg_data.get("reasoning")
                        ),
                    ),
                    finish_reason=c.get("finish_reason", "stop"),
                )
            )

        usage: CompletionUsage | None = None
        raw_usage = data.get("usage")
        if raw_usage and isinstance(raw_usage, dict):
            usage = CompletionUsage(
                prompt_tokens=int(raw_usage.get("prompt_tokens", 0)),
                completion_tokens=int(raw_usage.get("completion_tokens", 0)),
                total_tokens=int(raw_usage.get("total_tokens", 0)),
            )

        return ChatCompletionResponse(
            id=data.get("id", f"chatcmpl-{uuid.uuid4().hex[:24]}"),
            created=data.get("created", int(time.time())),
            model=request.model,
            choices=choices,
            usage=usage,
            system_fingerprint=data.get("system_fingerprint"),
        )

    async def stream_chat_completion(
        self,
        api_key: str,
        request: ChatCompletionRequest,
        provider_model_id: str,
    ) -> AsyncGenerator[ChatCompletionChunk, None]:
        """Stream chat completion chunks from OpenCode Zen via Server-Sent Events."""
        url = f"{self.BASE_URL}/chat/completions"
        headers = self._get_headers(api_key)
        payload = self._build_openai_payload(request, provider_model_id, stream=True)

        async with self._stream_request(
            "POST", url, headers=headers, json_data=payload
        ) as response:
            async for line in response.aiter_lines():
                clean_line = line.strip()
                if not clean_line or not clean_line.startswith("data:"):
                    continue

                raw_data = clean_line.removeprefix("data:").strip()
                if raw_data == "[DONE]":
                    break

                try:
                    chunk_dict = json.loads(raw_data)
                except json.JSONDecodeError:
                    continue

                choices: list[ChatChunkChoice] = []
                for i, c in enumerate(chunk_dict.get("choices", [])):
                    delta_data = c.get("delta") or {}
                    choices.append(
                        ChatChunkChoice(
                            index=c.get("index", i),
                            delta=ChatChunkDelta(
                                role=delta_data.get("role"),
                                content=delta_data.get("content"),
                                reasoning_content=(
                                    delta_data.get("reasoning_content")
                                    or delta_data.get("reasoning")
                                ),
                            ),
                            finish_reason=c.get("finish_reason"),
                        )
                    )

                usage: CompletionUsage | None = None
                raw_usage = chunk_dict.get("usage")
                if raw_usage and isinstance(raw_usage, dict):
                    usage = CompletionUsage(
                        prompt_tokens=int(raw_usage.get("prompt_tokens", 0)),
                        completion_tokens=int(raw_usage.get("completion_tokens", 0)),
                        total_tokens=int(raw_usage.get("total_tokens", 0)),
                    )

                yield ChatCompletionChunk(
                    id=chunk_dict.get("id", f"chatcmpl-{uuid.uuid4().hex[:24]}"),
                    created=chunk_dict.get("created", int(time.time())),
                    model=request.model,
                    choices=choices,
                    usage=usage,
                )
