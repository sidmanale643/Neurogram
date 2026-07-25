"""OpenAI-compatible structured-output adapters for Atlas LLM providers.

This module is deliberately transport-focused.  Extraction prompts and domain
operations build on it in the core layer, while this adapter preserves the
current JavaScript provider payloads, retries, and response recovery.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Mapping
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ..config import AtlasConfig
from ..exceptions import LLMConfigurationError, LLMResponseError

log = logging.getLogger(__name__)

DEFAULT_LLM_TIMEOUT_MS = 30_000
DEFAULT_LLM_MAX_RETRIES = 2
RETRYABLE_HTTP_STATUSES = frozenset({408, 409, 429})
T = TypeVar("T", bound=BaseModel)


class AsyncStructuredLLM:
    """Send a schema-backed request to TokenRouter or OpenRouter.

    The caller supplies the prompt and user JSON separately.  Neither is ever
    recorded in logs; logs contain only provider, model, schema name, status,
    and attempt metadata.
    """

    def __init__(
        self,
        config: AtlasConfig | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config or AtlasConfig.from_env(environ)
        self._environ = os.environ if environ is None else environ
        self._client = client

    @property
    def provider_name(self) -> str:
        return self.config.llm_provider

    @property
    def model(self) -> str:
        return self.config.resolved_llm_model

    def _api_key(self) -> str:
        api_key = self.config.api_key
        env_name = "TOKENROUTER_API_KEY" if self.provider_name == "tokenrouter" else "OPENROUTER_API_KEY"
        if not api_key:
            api_key = self._environ.get(env_name)
        if not api_key or api_key == "your-key-here":
            raise LLMConfigurationError(f"{env_name} not configured")
        if self.provider_name == "openrouter" and not api_key.startswith("sk-or-v1-"):
            raise LLMConfigurationError(
                "OPENROUTER_API_KEY is invalid: expected an OpenRouter key beginning with sk-or-v1-"
            )
        return api_key

    def build_request(
        self,
        *,
        system_message: str,
        user_content: Any,
        schema: Mapping[str, Any],
        schema_name: str,
        tool_name: str,
    ) -> dict[str, Any]:
        """Build the behavior-compatible OpenAI chat-completions payload."""
        uses_tool_extraction = self.provider_name == "tokenrouter" and self.model == "MiniMax-M3"
        serialized_user_content = (
            user_content
            if isinstance(user_content, str)
            else json.dumps(user_content, separators=(",", ":"), ensure_ascii=False)
        )
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": f"{system_message}\n\nCall {tool_name} with the structured result."
                    if uses_tool_extraction else system_message,
                },
                {"role": "user", "content": serialized_user_content},
            ],
            "temperature": 0.2,
        }
        if uses_tool_extraction:
            payload["thinking"] = {"type": "disabled"}
            payload["tools"] = [{
                "type": "function",
                "function": {
                    "name": tool_name,
                    "description": f"Submit the structured {schema_name.replace('_', ' ')}.",
                    "parameters": dict(schema),
                },
            }]
        else:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": dict(schema)},
            }
        if self.provider_name == "openrouter":
            payload["provider"] = {"require_parameters": True}
        return payload

    async def request(
        self,
        *,
        system_message: str,
        user_content: str,
        schema: Mapping[str, Any],
        schema_name: str,
        tool_name: str,
        response_model: type[T],
    ) -> T:
        api_key = self._api_key()
        payload = self.build_request(
            system_message=system_message, user_content=user_content, schema=schema,
            schema_name=schema_name, tool_name=tool_name,
        )
        log.info("requesting structured llm output", extra={"provider": self.provider_name, "model": self.model, "schema_name": schema_name})
        response = await self._post_with_retry(api_key, payload, schema_name)
        if response.is_error:
            message = _provider_error(response)
            log.error("llm api request failed", extra={"provider": self.provider_name, "schema_name": schema_name, "status": response.status_code})
            raise LLMResponseError(f"{self.provider_name} API error ({response.status_code}): {message}")
        try:
            data = response.json()
            message = data.get("choices", [{}])[0].get("message", {})
            calls = message.get("tool_calls") or []
            arguments = next((call.get("function", {}).get("arguments") for call in calls if call.get("function", {}).get("name") == tool_name), None)
            content = arguments if arguments is not None else message.get("content")
            if not content:
                raise LLMResponseError("No content in LLM response")
            parsed = parse_structured_content(content)
            return response_model.model_validate(parsed)
        except LLMResponseError:
            log.error("empty response from provider", extra={"schema_name": schema_name})
            raise
        except (json.JSONDecodeError, TypeError, ValueError, ValidationError) as error:
            log.error("invalid structured llm response", extra={"provider": self.provider_name, "schema_name": schema_name, "error_type": type(error).__name__})
            raise LLMResponseError(f"{schema_name} failed: LLM returned invalid JSON") from error

    async def _post_with_retry(self, api_key: str, payload: Mapping[str, Any], schema_name: str) -> httpx.Response:
        timeout_ms = _positive_integer_env(self._environ, "LLM_TIMEOUT_MS", DEFAULT_LLM_TIMEOUT_MS)
        max_retries = _non_negative_integer_env(self._environ, "LLM_MAX_RETRIES", DEFAULT_LLM_MAX_RETRIES)
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "HTTP-Referer": "http://localhost:3000", "X-Title": "Atlas"}
        for attempt in range(max_retries + 1):
            try:
                response = await self._post(headers, payload, timeout_ms)
                if not _retryable_status(response.status_code) or attempt == max_retries:
                    return response
                await response.aclose()
                log.warning("retrying llm api request", extra={"provider": self.provider_name, "schema_name": schema_name, "status": response.status_code, "attempt": attempt + 1})
            except httpx.TimeoutException as error:
                if attempt == max_retries:
                    raise LLMResponseError(f"{self.provider_name} API request timed out after {timeout_ms}ms") from error
                log.warning("retrying llm api request", extra={"provider": self.provider_name, "schema_name": schema_name, "error": "timeout", "attempt": attempt + 1})
            except httpx.HTTPError as error:
                if attempt == max_retries:
                    raise LLMResponseError(f"{self.provider_name} API request failed: {error}") from error
                log.warning("retrying llm api request", extra={"provider": self.provider_name, "schema_name": schema_name, "error": "network error", "attempt": attempt + 1})
            await asyncio.sleep(min(0.25 * (2**attempt), 2.0))
        raise LLMResponseError(f"{self.provider_name} API request failed")

    async def _post(self, headers: Mapping[str, str], payload: Mapping[str, Any], timeout_ms: int) -> httpx.Response:
        if self._client is not None:
            return await self._client.post(self.config.llm_base_url, headers=headers, json=payload, timeout=timeout_ms / 1000)
        async with httpx.AsyncClient() as client:
            return await client.post(self.config.llm_base_url, headers=headers, json=payload, timeout=timeout_ms / 1000)


def parse_structured_content(content: Any) -> Any:
    """Recover JSON from object, strings, fenced JSON, and content blocks."""
    if isinstance(content, dict):
        return content
    if isinstance(content, list):
        text = "".join(part if isinstance(part, str) else str(part.get("text", "")) for part in content)
    else:
        text = str(content or "")
    stripped = text.strip()
    candidates = (stripped, _unfence_json(stripped), _first_json_object(text))
    for candidate in candidates:
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
            return json.loads(parsed) if isinstance(parsed, str) else parsed
        except (json.JSONDecodeError, TypeError):
            continue
    raise ValueError("Invalid structured content")


def _unfence_json(text: str) -> str:
    if text.lower().startswith("```json"):
        text = text[7:].lstrip()
    elif text.startswith("```"):
        text = text[3:].lstrip()
    return text[:-3].rstrip() if text.endswith("```") else text


def _first_json_object(text: str) -> str:
    start, depth, in_string, escaped = text.find("{"), 0, False, False
    if start < 0:
        return ""
    for index, character in enumerate(text[start:], start):
        if in_string:
            escaped, in_string = (False, in_string) if escaped else (character == "\\", False if character == '"' else in_string)
        elif character == '"':
            in_string = True
        elif character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return ""


def _retryable_status(status: int) -> bool:
    return status in RETRYABLE_HTTP_STATUSES or status >= 500


def _positive_integer_env(env: Mapping[str, str], name: str, fallback: int) -> int:
    value = env.get(name, "")
    if not value:
        return fallback
    try:
        parsed = int(value)
    except ValueError as error:
        raise LLMConfigurationError(f"{name} must be a positive integer") from error
    if parsed <= 0:
        raise LLMConfigurationError(f"{name} must be a positive integer")
    return parsed


def _non_negative_integer_env(env: Mapping[str, str], name: str, fallback: int) -> int:
    value = env.get(name, "")
    if not value:
        return fallback
    try:
        parsed = int(value)
    except ValueError as error:
        raise LLMConfigurationError(f"{name} must be a non-negative integer") from error
    if parsed < 0:
        raise LLMConfigurationError(f"{name} must be a non-negative integer")
    return parsed


def _provider_error(response: httpx.Response) -> str:
    fallback = response.reason_phrase or "Request failed"
    text = response.text
    if not text:
        return fallback
    try:
        parsed = json.loads(text)
        message = parsed.get("error", {}).get("message") or parsed.get("message") or fallback
        return str(message)[:500]
    except (json.JSONDecodeError, AttributeError):
        return " ".join(text.split())[:500]
