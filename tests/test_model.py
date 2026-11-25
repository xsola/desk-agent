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
