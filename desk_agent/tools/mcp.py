import sys
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from desk_agent.contracts import ToolResult
from desk_agent.tools.process import child_environment


class MCP:
    def __init__(self, stack: AsyncExitStack):
        self.stack = stack
        self.session: ClientSession | None = None
        self.tools: dict = {}

    async def connect(self, script: Path, python: Path | None) -> None:
        if not script.is_file():
            raise FileNotFoundError(f"Desktop MCP script was not found: {script}")
        executable = python if python and python.is_file() else Path(sys.executable)
        params = StdioServerParameters(
            command=str(executable),
            args=[str(script)],
            cwd=str(script.parent),
            env=child_environment(),
        )
        streams = await self.stack.enter_async_context(stdio_client(params))
        self.session = await self.stack.enter_async_context(
            ClientSession(*streams, read_timeout_seconds=timedelta(seconds=12))
        )
        await self.session.initialize()
        cursor = None
        while True:
            result = await self.session.list_tools(cursor=cursor)
            self.tools.update({tool.name: tool for tool in result.tools})
            cursor = result.nextCursor
            if not cursor:
                break

    async def call(self, name: str, args: dict) -> ToolResult:
        if self.session is None or name not in self.tools:
            return ToolResult({"error": "unavailable_tool", "tool": name})
        try:
            result = await self.session.call_tool(name, args)
        except Exception as exc:
            return ToolResult({"error": "mcp_transport", "message": type(exc).__name__})
        image = next(
            (
                f"data:{item.mimeType};base64,{item.data}"
                for item in result.content
                if item.type == "image"
            ),
            None,
        )
        data = result.structuredContent or {
            "text": "\n".join(item.text for item in result.content if item.type == "text"),
        }
        if result.isError:
            data = {**data, "error": data.get("code", "mcp_error")}
        return ToolResult(data, image)
