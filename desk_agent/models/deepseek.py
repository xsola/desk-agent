import json
from collections.abc import Callable

import httpx

from desk_agent.contracts import Message, ModelReply, ToolCall

ENDPOINT = "https://api.deepseek.com/chat/completions"


class ModelError(Exception):
    pass


class DeepSeek:
    def __init__(self, client: httpx.AsyncClient, key: str, model: str):
        self.client = client
        self.headers = {"Authorization": f"Bearer {key}"}
        self.model = model

    def _body(self, messages: list[Message], max_tokens: int) -> dict:
        return {
            "model": self.model,
            "messages": messages,
            "thinking": {"type": "disabled"},
            "max_tokens": max_tokens,
        }

    async def complete(self, messages: list[Message], *, max_tokens: int) -> str:
        response = await self.client.post(
            ENDPOINT,
            headers=self.headers,
            json=self._body(messages, max_tokens),
        )
        self._validate(response)
        return response.json()["choices"][0]["message"]["content"] or ""

    async def turn(
        self,
        messages: list[Message],
        tools: list[dict],
        on_text: Callable[[str], None],
    ) -> ModelReply:
        body = {
            **self._body(messages, 3072),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            body["tools"] = tools
        content: list[str] = []
        pending: dict[int, dict] = {}
        usage: dict = {}
        reason = ""
        async with self.client.stream("POST", ENDPOINT, headers=self.headers, json=body) as reply:
            self._validate(reply)
            async for line in reply.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                chunk = json.loads(payload)
                if "error" in chunk:
                    raise ModelError("DeepSeek reported an error during streaming.")
                usage = chunk.get("usage") or usage
                if not chunk.get("choices"):
                    continue
                choice = chunk["choices"][0]
                reason = choice.get("finish_reason") or reason
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    piece = delta["content"]
                    content.append(piece)
                    on_text(piece)
                for call in delta.get("tool_calls") or []:
                    part = pending.setdefault(call["index"], {"id": "", "name": "", "args": ""})
                    function = call.get("function") or {}
                    part["id"] += call.get("id") or ""
                    part["name"] += function.get("name") or ""
                    part["args"] += function.get("arguments") or ""
        if not reason:
            raise ModelError("The DeepSeek stream ended before a complete response.")
        calls = [
            ToolCall(part["id"], part["name"], part["args"]) for _, part in sorted(pending.items())
        ]
        if reason in {"stop", "tool_calls"} and (
            (reason == "tool_calls" and not calls)
            or any(not call.id or not call.name for call in calls)
            or len({call.id for call in calls}) != len(calls)
        ):
            raise ModelError("DeepSeek returned incomplete or duplicate tool calls.")
        return ModelReply("".join(content), calls, usage, reason)

    @staticmethod
    def _validate(response: httpx.Response) -> None:
        if response.is_error:
            explanations = {
                401: "Check the API key in .env.",
                402: "Check the API account balance.",
                429: "The API is rate limiting requests.",
            }
            detail = explanations.get(response.status_code, "Check the model and request settings.")
            raise ModelError(f"DeepSeek returned HTTP {response.status_code}. {detail}")
