"""Optional LLM summaries. Everything still runs with no API key."""

from __future__ import annotations

import json
import os
import re
from typing import Protocol

from litradar.http import HttpClient, HttpError

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


class LLM(Protocol):
    label: str

    def complete(self, system: str, user: str) -> str: ...


class OpenAICompatible:
    """Chat completions API. Works for OpenAI and other compatible hosts."""

    def __init__(self, http: HttpClient, *, api_key: str, base_url: str, model: str, label: str) -> None:
        self.http = http
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.label = label

    def complete(self, system: str, user: str) -> str:
        response = self.http.post(
            f"{self.base_url}/chat/completions",
            json_body={
                "model": self.model,
                "temperature": 0.2,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            headers={"Authorization": f"Bearer {self.api_key}"},
            max_retries=1,
            max_retry_wait=8,
        )
        if response.status_code >= 400:
            snippet = " ".join(response.text.split())[:180]
            raise HttpError(f"LLM HTTP {response.status_code}: {snippet}", url=response.url, status=response.status_code)
        try:
            payload = response.json()
        except HttpError as exc:
            raise HttpError("LLM returned invalid JSON", url=response.url) from exc
        if not isinstance(payload, dict):
            raise HttpError("LLM returned an unexpected payload", url=response.url)
        try:
            return str(payload["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise HttpError("LLM response had no message content", url=response.url) from exc


class AnthropicClient:
    def __init__(self, http: HttpClient, *, api_key: str, model: str) -> None:
        self.http = http
        self.api_key = api_key
        self.model = model
        self.label = f"anthropic:{model}"

    def complete(self, system: str, user: str) -> str:
        response = self.http.post(
            "https://api.anthropic.com/v1/messages",
            json_body={
                "model": self.model,
                "max_tokens": 700,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            },
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
            max_retries=1,
            max_retry_wait=8,
        )
        if response.status_code >= 400:
            snippet = " ".join(response.text.split())[:180]
            raise HttpError(
                f"LLM HTTP {response.status_code}: {snippet}", url=response.url, status=response.status_code
            )
        try:
            payload = response.json()
        except HttpError as exc:
            raise HttpError("Anthropic response could not be read", url=response.url) from exc
        if not isinstance(payload, dict):
            raise HttpError("Anthropic response could not be read", url=response.url)
        parts = payload.get("content") or []
        text = "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
        if not text:
            raise HttpError("Anthropic response had no text", url=response.url)
        return text


def build_llm(http: HttpClient) -> LLM | None:
    """Pick a provider from the environment. No key means no LLM."""
    provider = os.environ.get("LITRADAR_LLM_PROVIDER", "").strip().lower()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not provider:
        if openai_key:
            provider = "openai"
        elif anthropic_key:
            provider = "anthropic"
        else:
            return None
    if provider in {"openai", "openai-compatible"}:
        if not openai_key:
            return None
        base = os.environ.get("OPENAI_BASE_URL", "").strip() or "https://api.openai.com/v1"
        model = os.environ.get("OPENAI_MODEL", "").strip() or "gpt-4o-mini"
        label = f"{provider}:{model}"
        return OpenAICompatible(http, api_key=openai_key, base_url=base, model=model, label=label)
    if provider == "anthropic":
        if not anthropic_key:
            return None
        model = os.environ.get("ANTHROPIC_MODEL", "").strip() or "claude-3-5-haiku-latest"
        return AnthropicClient(http, api_key=anthropic_key, model=model)
    raise ValueError(
        f"Unknown LITRADAR_LLM_PROVIDER {provider!r}. Use openai, openai-compatible, or anthropic."
    )


def parse_summary_json(text: str) -> tuple[str, str]:
    cleaned = _FENCE_RE.sub("", text.strip())
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    payload = json.loads(cleaned)
    if not isinstance(payload, dict):
        raise ValueError("LLM JSON was not an object")
    summary = str(payload.get("summary") or "").strip()
    why = str(payload.get("why") or "").strip()
    if not summary:
        raise ValueError("LLM JSON had an empty summary")
    return summary, why
