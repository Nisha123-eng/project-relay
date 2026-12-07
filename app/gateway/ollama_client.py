from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.exceptions import ProviderUnavailable

logger = logging.getLogger(__name__)


@dataclass
class ChatResponse:
    model: str
    content: str
    tokens_in: int
    tokens_out: int
    latency_ms: int


@dataclass
class EmbedResponse:
    model: str
    embeddings: list[list[float]]
    tokens_in: int
    latency_ms: int


class OllamaClient:
    """Thin HTTP client. Token counts always come from Ollama's response."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self.timeout = timeout_seconds or settings.ollama_timeout_seconds

    def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        json_schema: dict[str, Any] | None,
        options: dict[str, Any],
    ) -> ChatResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": options,
        }
        if json_schema is not None:
            payload["format"] = json_schema
        try:
            with httpx.Client(timeout=self.timeout) as client:
                response = client.post(f"{self.base_url}/api/chat", json=payload)
                response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable("Ollama chat timed out", error_class="ollama_timeout") from exc
        except httpx.HTTPStatusError as exc:
            raise ProviderUnavailable(
                f"Ollama returned HTTP {exc.response.status_code}: {exc.response.text[:300]}",
                error_class=f"ollama_http_{exc.response.status_code}",
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"Ollama unavailable: {exc}", error_class="ollama_unavailable") from exc

        body = response.json()
        message = body.get("message") or {}
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ProviderUnavailable("Ollama returned an empty message", error_class="ollama_empty")
        tokens_in = body.get("prompt_eval_count")
        tokens_out = body.get("eval_count")
        if tokens_in is None or tokens_out is None:
            raise ProviderUnavailable(
                "Ollama response is missing prompt_eval_count/eval_count; refusing to fabricate tokens",
                error_class="ollama_missing_token_metadata",
            )
        return ChatResponse(
            model=str(body.get("model") or model),
            content=content,
            tokens_in=int(tokens_in),
            tokens_out=int(tokens_out),
            latency_ms=int((body.get("total_duration") or 0) / 1_000_000),
        )

    def embed(self, *, model: str, inputs: list[str]) -> EmbedResponse:
        payload = {"model": model, "input": inputs}
        try:
            with httpx.Client(timeout=self.timeout) as client:
                response = client.post(f"{self.base_url}/api/embed", json=payload)
                response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable("Ollama embedding timed out", error_class="ollama_timeout") from exc
        except httpx.HTTPStatusError as exc:
            raise ProviderUnavailable(
                f"Ollama embedding returned HTTP {exc.response.status_code}",
                error_class=f"ollama_http_{exc.response.status_code}",
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(
                f"Ollama embedding unavailable: {exc}", error_class="ollama_unavailable"
            ) from exc

        body = response.json()
        embeddings = body.get("embeddings") or []
        if not embeddings:
            raise ProviderUnavailable("Ollama returned no embeddings", error_class="ollama_empty")
        return EmbedResponse(
            model=str(body.get("model") or model),
            embeddings=[[float(value) for value in vector] for vector in embeddings],
            tokens_in=int(body.get("prompt_eval_count") or 0),
            latency_ms=int((body.get("total_duration") or 0) / 1_000_000),
        )

    def health(self) -> bool:
        try:
            with httpx.Client(timeout=5) as client:
                return client.get(f"{self.base_url}/api/tags").status_code == 200
        except httpx.HTTPError:
            return False
