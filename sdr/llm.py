"""OpenAI-compatible chat client: JSON output, timeouts, 429/5xx backoff, real token counts.

Works with a keyless local server (mlx_lm.server on a Mac, Ollama on a CI runner) and with any
hosted OpenAI-compatible API if LLM_API_KEY is set."""
import asyncio
import json
import logging
import time
from dataclasses import dataclass

import httpx

from sdr.config import Settings, get_settings

log = logging.getLogger("llm")


class LLMError(RuntimeError):
    pass


def parse_json_object(content: str) -> dict:
    """Small local models sometimes wrap JSON in code fences; fall back to the outer {...}."""
    try:
        data = json.loads(content, strict=False)      # strict=False: literal newlines inside strings
    except json.JSONDecodeError:
        start, end = content.find("{"), content.rfind("}")
        if start < 0 or end <= start:
            raise
        data = json.loads(content[start:end + 1], strict=False)
    if not isinstance(data, dict):
        raise json.JSONDecodeError("not an object", content, 0)
    return data


@dataclass
class LLMResult:
    data: dict
    ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 1


class OpenAICompatLLM:
    def __init__(self, settings: Settings | None = None):
        s = settings or get_settings()
        self.base_url = s.llm_base_url.rstrip("/")
        self.model = s.llm_model
        self._key = s.llm_api_key
        self._client = httpx.AsyncClient(timeout=s.llm_timeout_s)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def complete_json(self, messages: list[dict], max_tokens: int = 400, temperature: float = 0,
                            seed: int = 7) -> LLMResult:
        body = {"model": self.model, "messages": messages, "temperature": temperature, "seed": seed,
                "max_tokens": max_tokens, "response_format": {"type": "json_object"}}
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        last, p_tok, c_tok, calls, total_ms = "", 0, 0, 0, 0
        for attempt in range(8):
            t0 = time.perf_counter()
            try:
                r = await self._client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
            except httpx.TimeoutException:
                last = "timeout"
                await asyncio.sleep(1 + attempt)
                continue
            except httpx.TransportError as e:
                raise LLMError(f"cannot reach {self.base_url}: {e}") from e
            ms = int((time.perf_counter() - t0) * 1000)
            if r.status_code == 429 or r.status_code >= 500:
                last = f"http {r.status_code}"
                wait = float(r.headers.get("retry-after", 0) or 0) or 2.0 * (attempt + 1)
                await asyncio.sleep(min(wait, 30))
                continue
            if r.status_code != 200:
                raise LLMError(f"http {r.status_code}: {r.text[:200]}")
            payload = r.json()
            usage = payload.get("usage") or {}
            p_tok += usage.get("prompt_tokens", 0)
            c_tok += usage.get("completion_tokens", 0)
            calls += 1
            total_ms += ms
            content = payload["choices"][0]["message"]["content"] or ""
            try:
                return LLMResult(parse_json_object(content), total_ms, p_tok, c_tok, calls)
            except json.JSONDecodeError:
                last = f"bad json: {content[:160]!r}"
                log.warning("non-JSON reply (attempt %d): %r", attempt + 1, content[:300])
                if attempt >= 2:
                    break
                body = {**body, "temperature": 0.4, "seed": 8 + attempt,
                        "messages": messages + [{"role": "user", "content": "Reply again with only the JSON object."}]}
        raise LLMError(f"gave up after retries ({last})")


class ScriptedLLM:
    """Test double: returns queued replies in order."""

    model = "scripted"

    def __init__(self, replies: list[dict]):
        self.replies = list(replies)
        self.seen: list[list[dict]] = []

    async def complete_json(self, messages: list[dict], max_tokens: int = 400, **kw) -> LLMResult:
        self.seen.append(messages)
        if not self.replies:
            raise LLMError("scripted replies exhausted")
        return LLMResult(self.replies.pop(0), 1, 100, 50)

    async def aclose(self) -> None:
        pass
