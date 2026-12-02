"""Language-model clients behind one interface (standard library only).

Providers: ``ollama`` (local), ``anthropic``, ``openai`` (and any OpenAI-compatible server via
``llm_base_url``). Request shapes follow each provider's documented chat API, but they have only
been tested against a local stand-in server, NOT the live services: run ``python main.py
llm-check`` once to verify your provider, model and key.

Safety properties: the API key is sent only in a header and is scrubbed from every error
message; loopback servers are never reached through a proxy; retries are bounded; responses
are size-capped.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from core.errors import LLMError

log = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 4_000_000
RETRY_STATUSES = {429, 500, 502, 503, 504, 529}
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"
ANTHROPIC_VERSION = "2023-06-01"
LOOPBACK = {"localhost", "127.0.0.1", "::1"}

Image = tuple[str, str]   # (media_type, base64 data)


@dataclass(frozen=True)
class ChatMessage:
    """One conversation turn. ``images`` are only sent to providers/models that accept them."""

    role: str                       # "user" or "assistant"
    content: str
    images: tuple[Image, ...] = ()


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration_ms: float = 0.0


class LLMClient(ABC):
    """Common behaviour: bounded retries, error scrubbing, loopback-aware HTTP."""

    provider = "abstract"

    def __init__(
        self, model: str, base_url: str, api_key: str = "", timeout: float = 120.0,
        max_tokens: int = 1024, temperature: float = 0.0, max_retries: int = 2,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.max_retries = max_retries
        self._sleep = time.sleep          # replaceable in tests

    # -- interface ---------------------------------------------------
    @abstractmethod
    def complete(self, system: str, messages: list[ChatMessage], json_mode: bool = True) -> LLMResponse:
        """Send a conversation and return the model's text reply."""

    def check(self, deep: bool = True) -> str:
        """Verify the setup; returns a human-readable summary.

        ``deep=True`` sends a tiny prompt (costs a few tokens on cloud providers); ``deep=False``
        makes no request unless the provider can be checked for free (a local Ollama server).
        """
        if not deep:
            return f"{self.provider}/{self.model} configured (run `python main.py llm-check` to test the connection)"
        reply = self.complete(
            "Reply with JSON only.", [ChatMessage("user", 'Reply with exactly {"ok": true}')]
        )
        used = f", {reply.input_tokens} in / {reply.output_tokens} out tokens" if reply.input_tokens is not None else ""
        return f"{self.provider}/{self.model} answered in {reply.duration_ms:.0f} ms{used}"

    # -- HTTP ----------------------------------------------------------
    def _scrub(self, text: str) -> str:
        return text.replace(self._api_key, "***") if self._api_key else text

    @staticmethod
    def _opener(url: str) -> urllib.request.OpenerDirector:
        host = (urlparse(url).hostname or "").lower()
        if host in LOOPBACK:                       # never route local traffic through a proxy
            return urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return urllib.request.build_opener()

    def _request(self, url: str, headers: dict[str, str], payload: dict[str, Any] | None) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        method = "POST" if payload is not None else "GET"
        host = urlparse(url).netloc
        for attempt in range(self.max_retries + 1):
            request = urllib.request.Request(
                url, data=body, method=method,
                headers={"Content-Type": "application/json", "Accept": "application/json", **headers},
            )
            more = attempt < self.max_retries
            try:
                with self._opener(url).open(request, timeout=self.timeout) as response:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise LLMError(f"{self.provider}: response larger than {MAX_RESPONSE_BYTES} bytes")
                try:
                    data = json.loads(raw)
                except ValueError:
                    raise LLMError(f"{self.provider}: the response was not valid JSON") from None
                if not isinstance(data, dict):
                    raise LLMError(f"{self.provider}: unexpected response shape")
                return data
            except urllib.error.HTTPError as exc:
                detail = self._scrub(exc.read(2000).decode("utf-8", "replace")).strip()[:300]
                if exc.code in RETRY_STATUSES and more:
                    self._backoff(attempt, exc.headers.get("Retry-After"))
                    continue
                hints = {401: " (check the API key)", 403: " (access denied)",
                         404: " (check the model name and base URL)"}
                raise LLMError(f"{self.provider} returned HTTP {exc.code}{hints.get(exc.code, '')}: {detail}") from None
            except urllib.error.URLError as exc:
                if isinstance(exc.reason, ConnectionRefusedError):
                    raise LLMError(f"Cannot connect to {self.provider} at {host}: connection refused (is it running?)") from None
                if more:
                    self._backoff(attempt, None)
                    continue
                raise LLMError(f"Cannot reach {self.provider} at {host}: {self._scrub(str(exc.reason))}") from None
            except (TimeoutError, OSError) as exc:
                if more:
                    self._backoff(attempt, None)
                    continue
                raise LLMError(f"{self.provider} request failed or timed out after {self.timeout:g}s: {self._scrub(str(exc))}") from None
        raise LLMError(f"{self.provider}: request failed")          # pragma: no cover

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        try:
            delay = float(retry_after) if retry_after else 1.0 * (2 ** attempt)
        except ValueError:
            delay = 1.0 * (2 ** attempt)
        log.warning("%s: transient error, retrying in %.1fs", self.provider, min(delay, 30.0))
        self._sleep(min(delay, 30.0))


def _tokens(data: dict[str, Any], a: str, b: str) -> tuple[int | None, int | None]:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else data
    ia, ib = usage.get(a), usage.get(b)
    return (ia if isinstance(ia, int) else None, ib if isinstance(ib, int) else None)


class OllamaClient(LLMClient):
    """Local models through Ollama's ``/api/chat``."""

    provider = "ollama"

    def __init__(self, *args: Any, num_ctx: int = 8192, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.num_ctx = num_ctx

    def complete(self, system: str, messages: list[ChatMessage], json_mode: bool = True) -> LLMResponse:
        chat: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            item: dict[str, Any] = {"role": m.role, "content": m.content}
            if m.images:
                item["images"] = [b64 for _, b64 in m.images]
            chat.append(item)
        payload: dict[str, Any] = {
            "model": self.model, "messages": chat, "stream": False,
            "options": {"temperature": self.temperature, "num_predict": self.max_tokens,
                        "num_ctx": self.num_ctx},
        }
        if json_mode:
            payload["format"] = "json"
        started = time.perf_counter()
        data = self._request(f"{self.base_url}/api/chat", {}, payload)
        message = data.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise LLMError("ollama: the response had no message content")
        i, o = _tokens(data, "prompt_eval_count", "eval_count")
        return LLMResponse(message["content"], self.model, i, o, (time.perf_counter() - started) * 1000)

    def check(self, deep: bool = True) -> str:
        data = self._request(f"{self.base_url}/api/tags", {}, None)
        names = [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]
        wanted = {self.model, f"{self.model}:latest"}
        if not wanted & set(names):
            shown = ", ".join(names[:8]) or "none installed"
            raise LLMError(f"ollama is running but model {self.model!r} is not installed "
                           f"(installed: {shown}). Run: ollama pull {self.model}")
        summary = f"ollama is running and has {self.model!r} ({len(names)} model(s) installed)"
        return f"{summary}; {super().check(deep=True)}" if deep else summary


class AnthropicClient(LLMClient):
    """Anthropic's Messages API."""

    provider = "anthropic"

    def complete(self, system: str, messages: list[ChatMessage], json_mode: bool = True) -> LLMResponse:
        chat = []
        for m in messages:
            blocks: list[dict[str, Any]] = [
                {"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}}
                for mt, b64 in m.images
            ]
            blocks.append({"type": "text", "text": m.content})
            chat.append({"role": m.role, "content": blocks})
        payload = {"model": self.model, "max_tokens": self.max_tokens, "temperature": self.temperature,
                   "system": system, "messages": chat}
        headers = {"x-api-key": self._api_key, "anthropic-version": ANTHROPIC_VERSION}
        started = time.perf_counter()
        data = self._request(f"{self.base_url}/v1/messages", headers, payload)
        blocks_out = data.get("content")
        if not isinstance(blocks_out, list):
            raise LLMError("anthropic: the response had no content")
        text = "".join(b.get("text", "") for b in blocks_out if isinstance(b, dict) and b.get("type") == "text")
        if not text:
            raise LLMError(f"anthropic: the reply contained no text (stop_reason={data.get('stop_reason')!r})")
        i, o = _tokens(data, "input_tokens", "output_tokens")
        return LLMResponse(text, self.model, i, o, (time.perf_counter() - started) * 1000)


class OpenAIClient(LLMClient):
    """OpenAI's chat completions API, or any compatible server (set ``llm_base_url``)."""

    provider = "openai"

    def __init__(self, *args: Any, official: bool = True, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._official = official

    def complete(self, system: str, messages: list[ChatMessage], json_mode: bool = True) -> LLMResponse:
        chat: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m.images:
                parts: list[dict[str, Any]] = [{"type": "text", "text": m.content}]
                parts += [{"type": "image_url", "image_url": {"url": f"data:{mt};base64,{b64}"}}
                          for mt, b64 in m.images]
                chat.append({"role": m.role, "content": parts})
            else:
                chat.append({"role": m.role, "content": m.content})
        payload: dict[str, Any] = {"model": self.model, "messages": chat, "max_tokens": self.max_tokens,
                                   "temperature": self.temperature}
        if json_mode and self._official:       # compatible servers may reject response_format
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        started = time.perf_counter()
        data = self._request(f"{self.base_url}/chat/completions", headers, payload)
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("openai: the response had no choices[0].message.content") from None
        if not isinstance(text, str) or not text:
            raise LLMError("openai: the reply contained no text")
        i, o = _tokens(data, "prompt_tokens", "completion_tokens")
        return LLMResponse(text, self.model, i, o, (time.perf_counter() - started) * 1000)


def create_llm_client(settings: Any) -> LLMClient:
    """Build the client selected by ``settings.llm_provider`` or raise a helpful :class:`LLMError`."""
    provider = settings.llm_provider
    common = dict(timeout=settings.llm_timeout, max_tokens=settings.llm_max_tokens,
                  temperature=settings.llm_temperature, max_retries=settings.llm_max_retries)
    if provider == "none":
        raise LLMError(
            "No language model is configured. Set llm_provider to ollama, anthropic or openai "
            "(for example OPERATOR_LLM_PROVIDER=ollama OPERATOR_LLM_MODEL=llama3.1).")
    if provider == "ollama":
        if not settings.llm_model:
            raise LLMError("llm_model is required for ollama (see `ollama list`), e.g. OPERATOR_LLM_MODEL=llama3.1")
        return OllamaClient(settings.llm_model, settings.llm_base_url or "http://localhost:11434",
                            num_ctx=settings.llm_num_ctx, **common)
    if provider == "anthropic":
        if not settings.api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set (put it in the environment or .env, never in a config file)")
        return AnthropicClient(settings.llm_model or DEFAULT_ANTHROPIC_MODEL,
                               settings.llm_base_url or "https://api.anthropic.com",
                               api_key=settings.api_key, **common)
    if provider == "openai":
        if not settings.llm_model:
            raise LLMError("llm_model is required for openai, e.g. OPERATOR_LLM_MODEL=<model name>")
        official = not settings.llm_base_url
        if official and not settings.api_key:
            raise LLMError("OPENAI_API_KEY is not set (put it in the environment or .env, never in a config file)")
        return OpenAIClient(settings.llm_model, settings.llm_base_url or "https://api.openai.com/v1",
                            api_key=settings.api_key, official=official, **common)
    raise LLMError(f"Unknown llm_provider {provider!r}")
