import asyncio
import json

import httpx

from desk_agent.models.deepseek import DeepSeek


def test_streamed_tool_arguments_and_usage_are_reassembled():
    async def exercise():
        def responder(request):
            body = json.loads(request.content)
            assert body["thinking"] == {"type": "disabled"}
            assert body["messages"][0]["content"][1]["type"] == "image_url"
            events = [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "one",
                                        "function": {"name": "desktop_click", "arguments": "{"},
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "function": {"arguments": "\u0022x\u0022:1}"},
                                    }
                                ]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                },
                {"choices": [], "usage": {"total_tokens": 300}},
            ]
            body = "\n\n".join(f"data: {json.dumps(event)}" for event in events)
            return httpx.Response(200, text=body + "\n\ndata: [DONE]\n\n")

        async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as client:
            model = DeepSeek(client, "not-a-real-key", "deepseek-flash")
            message = {
                "role": "user",
                "content": [
                    {"type": "text", "text": "click"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
                ],
            }
            result = await model.turn([message], [{"type": "function"}], lambda *_: None)
            assert result.calls[0].name == "desktop_click"
            assert json.loads(result.calls[0].arguments) == {"x": 1}
            assert result.usage["total_tokens"] == 300

    asyncio.run(exercise())


def test_transient_retries_and_permanent_failure():
    import pytest

    from desk_agent.models.deepseek import ModelError

    async def exercise(statuses, expected):
        seen = []

        def respond(request):
            status = statuses[len(seen)]
            seen.append(status)
            return httpx.Response(
                status,
                text='data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n',
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            model = DeepSeek(client, "test", "test")
            if expected:
                assert (await model.turn([], [], lambda _: None)).text == "ok"
            else:
                with pytest.raises(ModelError):
                    await model.turn([], [], lambda _: None)
        assert seen == statuses

    asyncio.run(exercise([429, 503, 200], True))
    asyncio.run(exercise([401], False))


def test_stream_idle_and_attempt_deadlines():
    import pytest

    from desk_agent.models.deepseek import ModelError

    async def exercise(attempt_timeout, idle_timeout):
        class Stalled(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b": heartbeat\n\n"
                await asyncio.sleep(10)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Stalled()))
        ) as client:
            model = DeepSeek(client, "test", "test", 1, attempt_timeout, idle_timeout)
            with pytest.raises(ModelError, match="TimeoutError"):
                async with asyncio.timeout(1):
                    await model.turn([], [], lambda _: None)

    asyncio.run(exercise(5, 0.02))
    asyncio.run(exercise(0.02, 5))
