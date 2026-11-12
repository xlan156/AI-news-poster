"""Small HTTP adapters shared by analysis, connection probes, and model discovery."""

from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from typing import Protocol
from urllib.parse import quote, urlsplit

import httpx

from .config import LLMConfig
from .credentials import resolve_key
from .providers import PROVIDERS


class ProviderError(Exception):
    def __init__(self, message: str, *, status: int | None = None,
                 transient: bool = False, retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.transient = transient
        self.retry_after = retry_after


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int


class LLMProvider(Protocol):
    def generate(self, prompt: str) -> LLMResponse: ...


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def validate_base_url(value: str) -> str:
    try:
        if not value.startswith("https://") or any(c.isspace() or ord(c) < 32 for c in value):
            raise ValueError
        parts = urlsplit(value)
        if not parts.hostname or parts.username is not None or parts.password is not None or "?" in value or "#" in value or "\\" in value:
            raise ValueError
        _ = parts.port
        httpx.URL(value)
    except (ValueError, httpx.InvalidURL):
        raise ValueError("Base URL 必须是没有凭据、查询参数或片段的 HTTPS 地址。") from None
    return value.rstrip("/")


class HTTPProvider:
    def __init__(self, settings: LLMConfig, api_key: str):
        self.settings = settings
        self.api_key = api_key
        provider = PROVIDERS[settings.provider]
        self.adapter = provider.adapter
        self.base_url = validate_base_url(settings.base_url or provider.endpoint())

    def request(self, method: str, path: str, *, body=None, params=None) -> dict:
        if self.adapter == "gemini":
            headers = {"x-goog-api-key": self.api_key}
        elif self.adapter == "anthropic":
            headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
        else:
            headers = {"Authorization": f"Bearer {self.api_key}"}
        try:
            with httpx.Client(timeout=self.settings.request_timeout) as client:
                url = self.base_url + path
                response = (client.post(url, headers=headers, json=body) if method == "POST"
                            else client.get(url, headers=headers, params=params))
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            raise ProviderError("provider network error", transient=True) from None
        status = response.status_code
        if not 200 <= status < 300:
            raise ProviderError(f"provider HTTP {status}", status=status,
                                transient=status in {408, 409, 429} or status >= 500,
                                retry_after=_retry_after(response.headers.get("Retry-After")))
        try:
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError
            return payload
        except ValueError:
            raise ProviderError("provider returned an invalid response") from None

    def generate(self, prompt: str, *, probe: bool = False) -> LLMResponse:
        provider = self.settings.provider
        model = self.settings.model
        max_tokens = self.settings.max_output_tokens
        if self.adapter == "gemini":
            model = model.removeprefix("models/")
            path = f"/models/{quote(model, safe='')}:generateContent"
            generation = {"maxOutputTokens": max_tokens}
            if not probe:
                generation["responseMimeType"] = "application/json"
            if self.settings.mode == "byok" and model.startswith("gemini-3"):
                generation["thinkingConfig"] = {"thinkingLevel": "LOW"}
            if probe:
                # Gemini includes thought tokens in the output budget.
                generation["maxOutputTokens"] = 512
            body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": generation}
        elif self.adapter == "anthropic":
            path = "/messages"
            body = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
        else:
            path = "/chat/completions"
            token_field = "max_completion_tokens" if provider == "openai" else "max_tokens"
            body = {"model": model, token_field: max_tokens, "messages": [{"role": "user", "content": prompt}]}
            if self.settings.mode == "byok":
                if provider == "deepseek" and model.startswith(("deepseek-flash", "deepseek-v4")):
                    body["thinking"] = {"type": "disabled"}
                elif provider == "qwen" and model in {"qwen-plus", "qwen-flash"}:
                    body["enable_thinking"] = False
                elif provider == "openai" and model.startswith("gpt-6"):
                    body["reasoning_effort"] = "low" if model.startswith(("gpt-6-astra", "gpt-6.1-sol")) else "none"
                    if probe and body["reasoning_effort"] == "low":
                        body[token_field] = 512
                elif provider == "openrouter" and model in {"openai/gpt-6-luna", "deepseek/deepseek-v4.1-flash-1017"}:
                    body["reasoning"] = {"enabled": False}
                elif probe and (provider in {"openrouter", "compatible"} or model.startswith(("o1", "o3", "o4"))):
                    body[token_field] = 512
        payload = self.request("POST", path, body=body)
        try:
            if self.adapter == "gemini":
                parts = payload["candidates"][0]["content"]["parts"]
                text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
                usage = payload.get("usageMetadata", {})
                input_tokens = usage.get("promptTokenCount", 0)
                output_tokens = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
            elif self.adapter == "anthropic":
                text = "".join(part["text"] for part in payload["content"] if part.get("type") == "text")
                usage = payload.get("usage", {})
                input_tokens, output_tokens = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
            else:
                text = payload["choices"][0]["message"]["content"]
                usage = payload.get("usage", {})
                input_tokens, output_tokens = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
            if not isinstance(text, str) or not text.strip() or self.api_key in text:
                raise ValueError
            input_tokens, output_tokens = int(input_tokens), int(output_tokens)
            if input_tokens < 0 or output_tokens < 0:
                raise ValueError
            return LLMResponse(text, input_tokens, output_tokens)
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            raise ProviderError("provider returned no usable text") from None


def make_provider(settings: LLMConfig, *, api_key: str | None = None) -> HTTPProvider:
    return HTTPProvider(settings, resolve_key(settings.api_key_ref) if api_key is None else api_key)
