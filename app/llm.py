"""Minimal OpenAI-compatible chat client with retries (works with NVIDIA NIM,
OpenRouter, vLLM, Ollama...). Uses only the standard library."""

import json
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol

from .config import settings


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResponse:
    message: dict
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ChatModel(Protocol):
    def chat(self, messages: list[dict], tools: list[dict]) -> LLMResponse: ...


class OpenAICompatibleClient:
    RETRY_STATUS = {408, 429, 500, 502, 503, 504}

    def __init__(self, api_key: str | None = None, base_url: str | None = None, model: str | None = None,
                 reasoning: bool | None = None, max_retries: int = 3, timeout: int = 90):
        self.api_key = api_key if api_key is not None else settings.api_key
        self.base_url = (base_url or settings.base_url).rstrip("/")
        self.model = model or settings.model
        self.reasoning = settings.reasoning if reasoning is None else reasoning
        self.max_retries = max_retries
        self.timeout = timeout

    def chat(self, messages: list[dict], tools: list[dict]) -> LLMResponse:
        if not self.api_key:
            raise LLMError("No API key configured. Set NVIDIA_API_KEY in .env (see README).")
        body = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.6 if self.reasoning else 0.2,
            "top_p": 0.95,
            "max_tokens": 2048,
        }
        if "nvidia.com" in self.base_url:
            # Nemotron's chat template switches reasoning traces on/off with this flag.
            body["chat_template_kwargs"] = {"enable_thinking": self.reasoning}
        data = json.dumps(body).encode()
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(f"{self.base_url}/chat/completions", data=data, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = json.load(resp)
                usage = payload.get("usage") or {}
                return LLMResponse(
                    message=payload["choices"][0]["message"],
                    prompt_tokens=usage.get("prompt_tokens", 0),
                    completion_tokens=usage.get("completion_tokens", 0),
                )
            except urllib.error.HTTPError as err:
                detail = err.read().decode(errors="replace")[:400]
                if err.code in self.RETRY_STATUS and attempt < self.max_retries:
                    time.sleep(min(2 ** attempt + random.random(), 10))
                    continue
                raise LLMError(f"LLM API returned {err.code}: {detail}") from err
            except (urllib.error.URLError, TimeoutError) as err:
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt + random.random(), 10))
                    continue
                raise LLMError(f"Could not reach LLM API: {err}") from err
            except (KeyError, IndexError, json.JSONDecodeError) as err:
                raise LLMError(f"Unexpected LLM response format: {err}") from err
        raise LLMError("LLM request failed after retries")
