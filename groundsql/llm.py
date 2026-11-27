"""Minimal LLM clients over plain HTTP (no SDK dependencies).

A model is named with a provider prefix:

    ollama:llama3.2          local Ollama (OpenAI-compatible endpoint)
    groq:openai/gpt-oss-120b
    openai:gpt-4o-mini
    anthropic:claude-sonnet-4-6
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Protocol

from . import __version__


class LLM(Protocol):
    name: str

    def complete(self, system: str, messages: list[dict]) -> str: ...


class LLMError(RuntimeError):
    pass


def _post(url: str, payload: dict, headers: dict, timeout: float, retries: int = 6) -> dict:
    body = json.dumps(payload).encode()
    all_headers = {"Content-Type": "application/json",
                   # Cloudflare-fronted APIs (Groq among them) reject urllib's default agent
                   # with "error code: 1010".
                   "User-Agent": f"groundsql/{__version__}", **headers}
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, headers=all_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            # Rate limits and overloads are worth waiting out; anything else is a real error.
            if e.code in (429, 500, 502, 503, 529) and attempt < retries:
                wait = e.headers.get("retry-after")
                try:
                    delay = min(float(wait), 60.0) if wait else 2.0 * 2 ** attempt
                except ValueError:
                    delay = 2.0 * 2 ** attempt
                time.sleep(delay)
                continue
            raise LLMError(f"{url} -> HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from e
        except urllib.error.URLError as e:
            raise LLMError(f"{url} unreachable: {e.reason}") from e
    raise LLMError(f"{url}: gave up after {retries} retries")  # pragma: no cover


class OpenAICompatible:
    def __init__(self, model: str, base_url: str, api_key: str | None = None, timeout: float = 120):
        self.name = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def complete(self, system: str, messages: list[dict]) -> str:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = _post(
            f"{self.base_url}/chat/completions",
            {
                "model": self.name,
                "temperature": 0,
                "messages": [{"role": "system", "content": system}, *messages],
            },
            headers,
            self.timeout,
        )
        return data["choices"][0]["message"]["content"] or ""


class Anthropic:
    def __init__(self, model: str, api_key: str, timeout: float = 120):
        self.name = model
        self.api_key = api_key
        self.timeout = timeout

    def complete(self, system: str, messages: list[dict]) -> str:
        data = _post(
            "https://api.anthropic.com/v1/messages",
            {
                "model": self.name,
                "max_tokens": 1024,
                "temperature": 0,
                "system": system,
                "messages": messages,
            },
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            self.timeout,
        )
        return "".join(b.get("text", "") for b in data.get("content", []))


class Scripted:
    """Replays canned responses. Used by tests and offline demos."""

    def __init__(self, responses: list[str], name: str = "scripted"):
        self.name = name
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    def complete(self, system: str, messages: list[dict]) -> str:
        self.calls.append([dict(m) for m in messages])
        if not self.responses:
            raise LLMError("scripted LLM ran out of responses")
        return self.responses.pop(0)


def _key(var: str) -> str:
    value = os.environ.get(var)
    if not value:
        raise LLMError(f"set {var} to use this provider")
    return value


def from_spec(spec: str) -> LLM:
    provider, _, model = spec.partition(":")
    if not model:
        raise LLMError(f"model spec must look like provider:model, got {spec!r}")
    if provider == "ollama":
        host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        return OpenAICompatible(model, f"{host}/v1")
    if provider == "groq":
        return OpenAICompatible(model, "https://api.groq.com/openai/v1", _key("GROQ_API_KEY"))
    if provider == "openai":
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        return OpenAICompatible(model, base, _key("OPENAI_API_KEY"))
    if provider == "anthropic":
        return Anthropic(model, _key("ANTHROPIC_API_KEY"))
    raise LLMError(f"unknown provider {provider!r} (use ollama, groq, openai or anthropic)")
