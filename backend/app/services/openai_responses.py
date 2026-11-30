from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any, Protocol, cast

from openai import AsyncOpenAI, omit
from openai.types.chat import ChatCompletionMessageParam
from openai.types.responses import (
    ResponseInputParam,
    ResponseTextConfigParam,
    ToolParam,
)
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.errors import ServiceUnavailableError
from app.core.security import safety_identifier

logger = logging.getLogger(__name__)
_TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}
_GEMINI_FALLBACK_MODELS = (
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
)


class ResponsesProviderRequest(BaseModel):
    """A server-only request boundary for the OpenAI Responses API."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    subject: str = Field(min_length=1, max_length=255)
    input_items: list[dict[str, Any]]
    instructions: str | None = None
    tools: list[dict[str, Any]] = Field(default_factory=list)
    previous_response_id: str | None = None
    text_format: dict[str, Any] | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)


class ResponsesProviderResult(BaseModel):
    response_id: str
    output_text: str = ""
    # Raw output stays in the active tool loop; the worker redacts before persistence.
    output_items: list[dict[str, Any]]
    tool_call_ids: list[str]


class ResponsesProvider(Protocol):
    async def create(self, request: ResponsesProviderRequest) -> ResponsesProviderResult: ...


class StructuredJsonProvider(Protocol):
    @property
    def model_name(self) -> str: ...

    async def create_structured_json(
        self,
        *,
        subject: str,
        instructions: str,
        user_prompt: str,
        schema_name: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = 0.2,
    ) -> tuple[dict[str, Any], str]: ...


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    if not cleaned:
        raise ServiceUnavailableError("The AI provider returned an empty response.")
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ServiceUnavailableError("The AI provider returned invalid JSON output.") from exc
    if not isinstance(parsed, dict):
        raise ServiceUnavailableError("The AI provider returned an unexpected JSON structure.")
    return parsed


class OpenAIResponsesProvider:
    """Server-only Responses API adapter that never exposes API keys through HTTP DTOs."""

    def __init__(self, settings: Settings) -> None:
        if settings.openai_api_key is None:
            raise RuntimeError(
                "CODEXFORGE_OPENAI_API_KEY is required before starting an AI workflow worker."
            )
        self._settings = settings
        self._client = AsyncOpenAI(
            api_key=settings.openai_api_key.get_secret_value(),
            timeout=60.0,
            max_retries=3,
        )

    @property
    def model_name(self) -> str:
        return self._settings.openai_model

    async def create(self, request: ResponsesProviderRequest) -> ResponsesProviderResult:
        text_config: ResponseTextConfigParam | Any = (
            cast(ResponseTextConfigParam, {"format": request.text_format})
            if request.text_format is not None
            else omit
        )
        try:
            response = await self._client.responses.create(
                model=self._settings.openai_model,
                instructions=(request.instructions if request.instructions is not None else omit),
                input=cast(ResponseInputParam, request.input_items),
                tools=cast(list[ToolParam], request.tools) if request.tools else omit,
                previous_response_id=request.previous_response_id,
                text=text_config,
                temperature=(request.temperature if request.temperature is not None else omit),
                safety_identifier=safety_identifier(request.subject, self._settings),
            )
        except Exception as exc:  # Provider details are never exposed to API callers.
            logger.warning(
                "OpenAI Responses call failed: type=%s status=%s model=%s",
                type(exc).__name__,
                getattr(exc, "status_code", None),
                self._settings.openai_model,
            )
            raise ServiceUnavailableError("The AI provider is temporarily unavailable.") from exc

        output_items = [_model_to_dict(item) for item in response.output]
        return ResponsesProviderResult(
            response_id=response.id,
            output_text=response.output_text or "",
            output_items=output_items,
            tool_call_ids=_tool_call_ids(output_items),
        )

    async def create_structured_json(
        self,
        *,
        subject: str,
        instructions: str,
        user_prompt: str,
        schema_name: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = 0.2,
    ) -> tuple[dict[str, Any], str]:
        """Run a Responses API call requesting strict JSON and parse the output text."""
        if schema_name and json_schema is not None:
            text_format: dict[str, Any] = {
                "type": "json_schema",
                "name": schema_name,
                "schema": json_schema,
                "strict": True,
            }
        else:
            text_format = {"type": "json_object"}

        result = await self.create(
            ResponsesProviderRequest(
                subject=subject,
                instructions=instructions,
                input_items=[{"role": "user", "content": user_prompt}],
                text_format=text_format,
                temperature=temperature,
            )
        )
        return _parse_json_object(result.output_text), result.response_id


class OpenAICompatibleChatProvider:
    """Server-only OpenAI-compatible Chat Completions adapter (e.g., Google AI Studio Gemini)."""

    def __init__(self, *, api_key: str, model: str, base_url: str) -> None:
        self._model = model
        self._base_url = base_url
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=60.0,
            max_retries=3,
        )

    @property
    def model_name(self) -> str:
        return self._model

    async def create_structured_json(
        self,
        *,
        subject: str,
        instructions: str,
        user_prompt: str,
        schema_name: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = 0.2,
    ) -> tuple[dict[str, Any], str]:
        del subject  # Not forwarded to external compatible chat providers.
        response_format: Any
        if schema_name and json_schema is not None:
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "schema": json_schema,
                    "strict": True,
                },
            }
        else:
            response_format = {"type": "json_object"}

        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": user_prompt},
        ]
        candidate_models = [self._model]
        if "generativelanguage.googleapis.com" in self._base_url:
            for fallback in _GEMINI_FALLBACK_MODELS:
                if fallback not in candidate_models:
                    candidate_models.append(fallback)

        last_exc: Exception | None = None
        response: Any = None
        for index, model_id in enumerate(candidate_models):
            try:
                response = await self._client.chat.completions.create(
                    model=model_id,
                    messages=messages,
                    response_format=response_format,
                    temperature=temperature if temperature is not None else omit,
                )
                break
            except Exception as exc:  # Provider details are never exposed to API callers.
                last_exc = exc
                status_code = getattr(exc, "status_code", None)
                logger.warning(
                    "Compatible LLM call failed: type=%s status=%s model=%s attempt=%s",
                    type(exc).__name__,
                    status_code,
                    model_id,
                    index + 1,
                )
                is_transient = status_code is None or status_code in _TRANSIENT_STATUS_CODES
                if not is_transient or index == len(candidate_models) - 1:
                    raise ServiceUnavailableError(
                        "The AI provider is temporarily unavailable."
                    ) from exc

        if response is None:
            raise ServiceUnavailableError(
                "The AI provider is temporarily unavailable."
            ) from last_exc

        choice_content = ""
        if response.choices and response.choices[0].message.content:
            choice_content = response.choices[0].message.content
        return _parse_json_object(choice_content), (response.id or "chatcmpl")


def _secret_value(secret: Any) -> str | None:
    if secret is None:
        return None
    raw = str(secret.get_secret_value()).strip()
    return raw or None


def create_llm_provider(settings: Settings) -> StructuredJsonProvider | None:
    """Select the configured server-side LLM provider from settings."""
    openai_key = _secret_value(settings.openai_api_key)
    gemini_key = _secret_value(settings.gemini_api_key)
    choice = settings.llm_provider
    if choice == "gemini":
        if gemini_key is None:
            return None
        return OpenAICompatibleChatProvider(
            api_key=gemini_key,
            model=settings.gemini_model,
            base_url=settings.gemini_base_url,
        )
    if choice == "openai":
        if openai_key is None:
            return None
        return OpenAIResponsesProvider(settings)

    if gemini_key is not None and openai_key is None:
        return OpenAICompatibleChatProvider(
            api_key=gemini_key,
            model=settings.gemini_model,
            base_url=settings.gemini_base_url,
        )
    if openai_key is not None:
        return OpenAIResponsesProvider(settings)
    if gemini_key is not None:
        return OpenAICompatibleChatProvider(
            api_key=gemini_key,
            model=settings.gemini_model,
            base_url=settings.gemini_base_url,
        )
    return None


def _model_to_dict(item: Any) -> dict[str, Any]:
    if hasattr(item, "model_dump"):
        dumped = item.model_dump(mode="json")
        if isinstance(dumped, dict):
            return dumped
    if isinstance(item, Mapping):
        return dict(item)
    raise TypeError("The Responses API returned an unsupported output item.")


def _tool_call_ids(items: Sequence[Mapping[str, Any]]) -> list[str]:
    identifiers: list[str] = []
    for item in items:
        call_id = item.get("call_id")
        if isinstance(call_id, str):
            identifiers.append(call_id)
    return identifiers


def redact_provider_output_items(
    items: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Create bounded audit metadata while retaining tool-loop identifiers."""

    redacted: list[dict[str, Any]] = []
    for item in items:
        retained: dict[str, Any] = {}
        for key in ("id", "type", "status", "name", "call_id"):
            value = item.get(key)
            if isinstance(value, (str, int, float, bool)) or value is None:
                retained[key] = value
        redacted.append(retained)
    return redacted
