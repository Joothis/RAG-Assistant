"""Chat-model provider interface: Ollama (native API), any OpenAI-compatible endpoint, or a fake.

One small interface for generation, routing/scope classification and the eval judge, so the
model is a config change (ADR 0012). Every call reports tokens and wall time for cost/latency
accounting. No call has tools or side effects: the model only ever returns text.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Literal, Protocol

import httpx

from rag.config import Settings, get_settings

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Role
    content: str


@dataclass(frozen=True, slots=True)
class LLMResult:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    duration_ms: float


@dataclass(slots=True)
class StreamState:
    """Filled in while `stream` yields text deltas; complete once the iterator is exhausted."""

    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    duration_ms: float = 0.0
    text_parts: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(self.text_parts)


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    model: str

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResult: ...

    def stream(
        self, messages: Sequence[ChatMessage], state: StreamState, *, max_tokens: int | None = None
    ) -> Iterator[str]: ...


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class OllamaLLM:
    """Native Ollama /api/chat: lets us switch thinking off (D2) and request JSON schemas."""

    def __init__(
        self, base_url: str, model: str, *, timeout_s: float, max_tokens: int, num_ctx: int
    ) -> None:
        self.model = model
        self.max_tokens = max_tokens
        self.num_ctx = num_ctx
        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s)

    def _payload(
        self,
        messages: Sequence[ChatMessage],
        max_tokens: int | None,
        stream: bool,
        json_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": stream,
            "think": False,
            "keep_alive": "30m",
            "options": {
                "temperature": 0,
                "seed": 7,
                "num_predict": max_tokens or self.max_tokens,
                "num_ctx": self.num_ctx,
            },
        }
        if json_schema is not None:
            payload["format"] = json_schema
        return payload

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResult:
        start = time.perf_counter()
        try:
            resp = self._client.post(
                "/api/chat", json=self._payload(messages, max_tokens, False, json_schema)
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama call failed: {exc.__class__.__name__}") from exc
        body = resp.json()
        text = body.get("message", {}).get("content", "")
        return LLMResult(
            text=text,
            model=self.model,
            tokens_in=int(body.get("prompt_eval_count") or 0),
            tokens_out=int(body.get("eval_count") or 0),
            duration_ms=(time.perf_counter() - start) * 1000,
        )

    def stream(
        self, messages: Sequence[ChatMessage], state: StreamState, *, max_tokens: int | None = None
    ) -> Iterator[str]:
        start = time.perf_counter()
        state.model = self.model
        try:
            with self._client.stream(
                "POST", "/api/chat", json=self._payload(messages, max_tokens, True)
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    delta = chunk.get("message", {}).get("content", "")
                    if delta:
                        state.text_parts.append(delta)
                        yield delta
                    if chunk.get("done"):
                        state.tokens_in = int(chunk.get("prompt_eval_count") or 0)
                        state.tokens_out = int(chunk.get("eval_count") or 0)
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama stream failed: {exc.__class__.__name__}") from exc
        finally:
            state.duration_ms = (time.perf_counter() - start) * 1000


class OpenAICompatibleLLM:
    """Any /v1/chat/completions endpoint (vLLM, llama.cpp server, LM Studio, hosted APIs)."""

    def __init__(
        self, base_url: str, model: str, api_key: str | None, *, timeout_s: float, max_tokens: int
    ) -> None:
        self.model = model
        self.max_tokens = max_tokens
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout_s, headers=headers
        )

    def _payload(
        self, messages: Sequence[ChatMessage], max_tokens: int | None, stream: bool
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": 0,
            "max_tokens": max_tokens or self.max_tokens,
            "stream": stream,
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResult:
        start = time.perf_counter()
        payload = self._payload(messages, max_tokens, False)
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": json_schema},
            }
        try:
            resp = self._client.post("/chat/completions", json=payload)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM call failed: {exc.__class__.__name__}") from exc
        body = resp.json()
        usage = body.get("usage") or {}
        return LLMResult(
            text=body["choices"][0]["message"].get("content") or "",
            model=self.model,
            tokens_in=int(usage.get("prompt_tokens") or 0),
            tokens_out=int(usage.get("completion_tokens") or 0),
            duration_ms=(time.perf_counter() - start) * 1000,
        )

    def stream(
        self, messages: Sequence[ChatMessage], state: StreamState, *, max_tokens: int | None = None
    ) -> Iterator[str]:
        start = time.perf_counter()
        state.model = self.model
        try:
            with self._client.stream(
                "POST", "/chat/completions", json=self._payload(messages, max_tokens, True)
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    if chunk.get("usage"):
                        state.tokens_in = int(chunk["usage"].get("prompt_tokens") or 0)
                        state.tokens_out = int(chunk["usage"].get("completion_tokens") or 0)
                    for choice in chunk.get("choices") or []:
                        delta = (choice.get("delta") or {}).get("content") or ""
                        if delta:
                            state.text_parts.append(delta)
                            yield delta
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM stream failed: {exc.__class__.__name__}") from exc
        finally:
            state.duration_ms = (time.perf_counter() - start) * 1000


_SOURCE_RE = re.compile(r"^\[(\d+)\]", re.MULTILINE)


class FakeLLM:
    """Deterministic stand-in for tests and CI: no model download, no network.

    - With a JSON schema it returns `{"route": ..., "in_scope": true}`-style objects built from
      simple keyword rules, so routing and scope paths are exercised.
    - Otherwise, if the prompt contains numbered sources ("[1] ..."), it answers with the first
      sentence of source [1] and cites it; with no sources it says it does not know.
    """

    model = "fake-llm"

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResult:
        prompt = "\n".join(m.content for m in messages)
        text = self._json(prompt, json_schema) if json_schema else self._answer(prompt)
        return LLMResult(text, self.model, _approx_tokens(prompt), _approx_tokens(text), 0.0)

    def stream(
        self, messages: Sequence[ChatMessage], state: StreamState, *, max_tokens: int | None = None
    ) -> Iterator[str]:
        result = self.complete(messages, max_tokens=max_tokens)
        state.model, state.tokens_in, state.tokens_out = self.model, result.tokens_in, 0
        for word in result.text.split(" "):
            piece = word + " "
            state.text_parts.append(piece)
            state.tokens_out += 1
            yield piece

    @staticmethod
    def _json(prompt: str, schema: dict[str, Any]) -> str:
        question = prompt.rsplit("Question:", 1)[-1].lower()
        props = schema.get("properties", {})
        out: dict[str, Any] = {}
        analytic = re.search(r"\b(total|sum|average|how many|count|highest|lowest|per )", question)
        if "route" in props:
            out["route"] = "analytics" if analytic else "lookup"
        if "in_scope" in props:
            out["in_scope"] = not re.search(r"\b(poem|recipe|weather|joke|football)\b", question)
        if "sql" in props:
            out["sql"] = "SELECT 1 AS one"
        for key, spec in props.items():
            out.setdefault(key, "" if spec.get("type") == "string" else None)
        return json.dumps(out)

    @staticmethod
    def _answer(prompt: str) -> str:
        sources = re.split(r"^\[(\d+)\][^\n]*\n", prompt, flags=re.MULTILINE)
        if len(sources) < 3:
            return "I don't know based on the documents you can access."
        number, body = sources[1], sources[2]
        body = body.split("</source>")[0].strip()
        first = re.split(r"(?<=[.!?])\s|\n", body.strip(), maxsplit=1)[0].strip()
        return f"{first} [{number}]"


def build_llm(
    settings: Settings,
    *,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
) -> LLM:
    provider = provider or settings.llm_provider
    model = model or settings.llm_model
    base_url = base_url or settings.llm_base_url
    if provider == "fake":
        return FakeLLM()
    if provider == "ollama":
        return OllamaLLM(
            base_url,
            model,
            timeout_s=settings.llm_timeout_s,
            max_tokens=settings.llm_max_tokens,
            num_ctx=settings.llm_num_ctx,
        )
    key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else None
    return OpenAICompatibleLLM(
        base_url, model, key, timeout_s=settings.llm_timeout_s, max_tokens=settings.llm_max_tokens
    )


@lru_cache
def get_llm() -> LLM:
    return build_llm(get_settings())


@lru_cache
def get_judge() -> LLM:
    s = get_settings()
    return build_llm(s, provider=s.judge_provider, model=s.judge_model, base_url=s.judge_base_url)
